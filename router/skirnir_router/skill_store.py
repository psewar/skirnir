"""Reviewed skills of a skills scope in the session store (ADR-0198): one row per version of one skill.

States: proposed -> approved | rejected | expired | withdrawn | revoked; approved -> superseded | withdrawn. Description
and text exist only while a version is proposed or approved. A version that was never approved is deleted once its
expires_at passes after it closed (the review window again, so its proposer can still read the outcome); approved,
superseded and withdrawn published versions stay as the record of what was served. Version numbers count published
versions: a proposal carries the number it would get, so published versions are 1, 2, 3 without gaps.

The statements are PostgreSQL's; the SQLite store translates them (sqlite_store.translate). The caller (memory_skills.py)
checked the client's role; the scope key binds each row to its scope, so a key of another scope finds nothing.
Methods return their result or a Problem (outcome.py).
"""
from uuid import uuid4

from .outcome import Problem, not_found
from .session_types import database, record

SKILL_NOT_FOUND = not_found("skill not found")
PROPOSAL_OPEN = Problem(409, "a proposal for this skill name is already open in this scope", "proposal_open")
SKILLS_FULL = Problem(409, "the skills scope already holds skills_max approved skills", "skills_full")
# 429, not 503: retrying does not help until a reviewer decides; only this writer is refused, as in ADR-0145.
BACKLOG_FULL = Problem(429, "proposals awaiting review reached review_max_held for this client", "review_backlog_full")
NOT_OPEN = Problem(409, "skill version is not in a state this decision applies to", "not_open")
# decision -> (states it applies to, new state)
DECISIONS = {"approve": (("proposed",), "approved"), "reject": (("proposed",), "rejected"),
             "revoke": (("proposed",), "revoked"), "withdraw": (("proposed", "approved"), "withdrawn")}
# The provenance columns, everything but the text.
SUMMARY = ("id,scope_key,shared_scope,name,version,state,description,digest,size,proposer,project,approver,approved_at,"
           "closed_by,closed_at,expires_at,created_at,updated_at")
REFUSED = "('rejected','expired','withdrawn','revoked')"


class SkillStore:
    @database
    async def skill_propose(self, key, shared_scope, proposer, project, skill, expire_days, max_open, max_skills):
        """{"row": the version, "created": whether this call admitted it}. A new proposal (skills.Skill) is admitted as
        `proposed`; the same open proposal of the same proposer, or the approved version with the same text, is returned
        as it is. A Problem for an open proposal of another text or proposer, a full scope or a full backlog."""
        async with self.transaction() as (conn, tx):
            await conn.execute("SELECT pg_advisory_xact_lock(7365471202494)")
            open_row = await conn.fetchrow(f"""SELECT {SUMMARY} FROM skirnir_sessions.memory_skills
                WHERE scope_key=$1 AND name=$2 AND state='proposed'""", key, skill.name)
            if open_row:
                if open_row["proposer"] == proposer and open_row["digest"] == skill.digest:
                    return {"row": record(open_row), "created": False}
                return tx.reject(PROPOSAL_OPEN)
            current = await conn.fetchrow(f"""SELECT {SUMMARY} FROM skirnir_sessions.memory_skills
                WHERE scope_key=$1 AND name=$2 AND state='approved'""", key, skill.name)
            if current and current["digest"] == skill.digest:
                return {"row": record(current), "created": False}   # this text is already published: nothing to review
            if current is None:
                approved = await conn.fetchval("""SELECT count(*) FROM skirnir_sessions.memory_skills
                    WHERE scope_key=$1 AND state='approved'""", key)
                if approved >= max_skills:
                    return tx.reject(SKILLS_FULL)
            waiting = await conn.fetchval("""SELECT count(*) FROM skirnir_sessions.memory_skills
                WHERE scope_key=$1 AND proposer=$2 AND state='proposed'""", key, proposer)
            if waiting >= max_open:
                return tx.reject(BACKLOG_FULL)
            version = await conn.fetchval("""SELECT COALESCE(MAX(version),0)+1 FROM skirnir_sessions.memory_skills
                WHERE scope_key=$1 AND name=$2 AND approved_at IS NOT NULL""", key, skill.name)
            row = await conn.fetchrow(f"""INSERT INTO skirnir_sessions.memory_skills(id,scope_key,shared_scope,name,version,state,
                    description,body,digest,size,proposer,project,expires_at)
                VALUES($1,$2,$3,$4,$5,'proposed',$6,$7,$8,$9,$10,$11,clock_timestamp()+$12*interval '1 day') RETURNING {SUMMARY}""",
                uuid4(), key, shared_scope, skill.name, version, skill.description, skill.content, skill.digest, skill.size,
                proposer, project, expire_days)
            return {"row": record(row), "created": True}

    @database
    async def skill_list(self, key, limit, offset):
        """{"items": one page of the approved skills of a scope by name, without text, "total": their number}."""
        async with self.connection() as conn:
            rows = await conn.fetch(f"""SELECT {SUMMARY} FROM skirnir_sessions.memory_skills
                WHERE scope_key=$1 AND state='approved' ORDER BY name LIMIT $2 OFFSET $3""", key, limit, offset)
            total = await conn.fetchval("""SELECT count(*) FROM skirnir_sessions.memory_skills
                WHERE scope_key=$1 AND state='approved'""", key)
            return {"items": [record(row) for row in rows], "total": total}

    @database
    async def skill_get(self, key, name):
        """The approved version of a skill with its text, or SKILL_NOT_FOUND."""
        async with self.connection() as conn:
            row = await conn.fetchrow("""SELECT * FROM skirnir_sessions.memory_skills
                WHERE scope_key=$1 AND name=$2 AND state='approved'""", key, name)
            return record(row) if row else SKILL_NOT_FOUND

    @database
    async def skill_find(self, skill_id):
        """One version by id, in any state, without its text, or SKILL_NOT_FOUND. The caller checks who may see it."""
        async with self.connection() as conn:
            row = await conn.fetchrow(f"SELECT {SUMMARY} FROM skirnir_sessions.memory_skills WHERE id=$1", skill_id)
            return record(row) if row else SKILL_NOT_FOUND

    @database
    async def skill_proposals(self, key, limit, offset):
        """One page of the open proposals of a scope, oldest first, with text, each with `replaces`: the approved
        version of the same name it would supersede ({id, version, digest}), or None."""
        async with self.connection() as conn:
            rows = [record(row) for row in await conn.fetch("""SELECT * FROM skirnir_sessions.memory_skills
                WHERE scope_key=$1 AND state='proposed' ORDER BY created_at,id LIMIT $2 OFFSET $3""", key, limit, offset)]
            names = [row["name"] for row in rows]
            current = {row["name"]: {"id": str(row["id"]), "version": row["version"], "digest": row["digest"]}
                       for row in await conn.fetch("""SELECT id,name,version,digest FROM skirnir_sessions.memory_skills
                           WHERE scope_key=$1 AND state='approved' AND name=ANY($2::text[])""", key, names)}
            return [{**row, "replaces": current.get(row["name"])} for row in rows]

    @database
    async def skill_decide(self, skill_id, key, decision, actor, max_skills, allowed=None):
        """A decision on one version of this scope: approve (superseding the approved version of the same name), reject,
        revoke (the proposer lost its right) or withdraw. `allowed` narrows the states this caller may decide on (a
        proposer withdraws only its open proposal); it is checked here, under the lock, because the caller's own check
        ran on an earlier read. {"row": the version after the change, "superseded": id or None}; SKILL_NOT_FOUND for
        another scope, NOT_OPEN when the state does not allow it (also a proposal past its review deadline that
        maintenance has not expired yet), SKILLS_FULL."""
        if decision not in DECISIONS:
            raise ValueError("invalid skill decision")  # exception-ok: programming error (violated invariant)
        states, new = DECISIONS[decision]
        async with self.transaction() as (conn, tx):
            await conn.execute("SELECT pg_advisory_xact_lock(7365471202494)")
            row = await conn.fetchrow(f"""SELECT {SUMMARY},(state='proposed' AND expires_at<=clock_timestamp()) AS overdue
                FROM skirnir_sessions.memory_skills WHERE id=$1 FOR UPDATE""", skill_id)
            if not row or row["scope_key"] != key:
                return tx.reject(SKILL_NOT_FOUND)
            if row["state"] not in states or (allowed is not None and row["state"] not in allowed):
                return tx.reject(NOT_OPEN)
            if decision == "approve" and row["overdue"]:
                return tx.reject(NOT_OPEN)
            superseded = None
            if decision == "approve":
                current = await conn.fetchrow("""SELECT id FROM skirnir_sessions.memory_skills
                    WHERE scope_key=$1 AND name=$2 AND state='approved' FOR UPDATE""", key, row["name"])
                if current is None:
                    approved = await conn.fetchval("""SELECT count(*) FROM skirnir_sessions.memory_skills
                        WHERE scope_key=$1 AND state='approved'""", key)
                    if approved >= max_skills:
                        return tx.reject(SKILLS_FULL)
                else:
                    superseded = current["id"]
                    await conn.execute("""UPDATE skirnir_sessions.memory_skills SET state='superseded',description=NULL,body=NULL,
                        closed_by=$2,closed_at=clock_timestamp(),updated_at=clock_timestamp() WHERE id=$1""", superseded, actor)
                changed = await conn.fetchrow(f"""UPDATE skirnir_sessions.memory_skills SET state='approved',approver=$2,
                    approved_at=clock_timestamp(),expires_at=NULL,updated_at=clock_timestamp() WHERE id=$1 RETURNING {SUMMARY}""",
                    skill_id, actor)
            elif row["state"] == "approved":   # a published version withdrawn: kept, without text, as the record
                changed = await conn.fetchrow(f"""UPDATE skirnir_sessions.memory_skills SET state='withdrawn',description=NULL,
                    body=NULL,closed_by=$2,closed_at=clock_timestamp(),updated_at=clock_timestamp() WHERE id=$1 RETURNING {SUMMARY}""",
                    skill_id, actor)
            else:   # a proposal closed without approval: deleted one review window later (skill_maintain)
                changed = await conn.fetchrow(f"""UPDATE skirnir_sessions.memory_skills SET state=$3,description=NULL,body=NULL,
                    closed_by=$2,closed_at=clock_timestamp(),expires_at=clock_timestamp()+(expires_at-created_at),
                    updated_at=clock_timestamp() WHERE id=$1 RETURNING {SUMMARY}""", skill_id, actor, new)
            return {"row": record(changed), "superseded": str(superseded) if superseded else None}

    @database
    async def skill_maintain(self):
        """Proposals past their review deadline become expired (text dropped); versions closed without approval are
        deleted once their expires_at passed. (expired, deleted), at most 100 of each per call."""
        async with self.transaction() as (conn, tx):
            expired = await conn.execute("""UPDATE skirnir_sessions.memory_skills SET state='expired',description=NULL,body=NULL,
                closed_at=clock_timestamp(),expires_at=clock_timestamp()+(expires_at-created_at),updated_at=clock_timestamp()
                WHERE id IN (SELECT id FROM skirnir_sessions.memory_skills WHERE state='proposed' AND expires_at<=clock_timestamp()
                    ORDER BY expires_at FOR UPDATE SKIP LOCKED LIMIT 100)""")
            deleted = await conn.execute(f"""DELETE FROM skirnir_sessions.memory_skills
                WHERE id IN (SELECT id FROM skirnir_sessions.memory_skills WHERE state IN {REFUSED} AND approved_at IS NULL
                    AND expires_at<=clock_timestamp() ORDER BY expires_at FOR UPDATE SKIP LOCKED LIMIT 100)""")
            return int(expired.split()[-1]), int(deleted.split()[-1])

    @database
    async def skill_counts(self):
        """{shared scope name: {"proposed": n, "approved": n}} for /admin/context; counts only, never names or text."""
        async with self.connection() as conn:
            rows = await conn.fetch("""SELECT shared_scope,state,count(*) AS n FROM skirnir_sessions.memory_skills
                WHERE state IN ('proposed','approved') GROUP BY shared_scope,state""")
            counts = {}
            for row in rows:
                counts.setdefault(row["shared_scope"], {"proposed": 0, "approved": 0})[row["state"]] = row["n"]
            return counts
