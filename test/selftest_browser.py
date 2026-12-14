#!/usr/bin/env python3
"""Self-test (TM-03, ADR-0065, ADR-0128, ADR-0130, ADR-0163, ADR-0164, ADR-0165): browser-facing protections of the control UI.

Headers: the UI, its script and style sheet, admin JSON and refusals carry the Content-Security-Policy (scripts and styles
only from the router: no 'unsafe-inline', no 'unsafe-eval'; no foreign code, connect-src 'self', frame-ancestors 'none',
...), X-Frame-Options DENY, nosniff and no referrer; the API port carries nosniff and no referrer. /ui.js and /ui.css
need the control login like the page. Styles: no style element or attribute in ui.html or in markup ui.js builds; every
utility class the markup uses is defined in ui.css; the legend classes have the colours of the charts' palette.
CORS: no answer carries Access-Control-Allow-*, also not for a foreign Origin or a preflight.
UI (static, ui.html and ui.js): no inline event handler and no inline script anywhere; ui.js builds markup from DOM nodes
only (no innerHTML, outerHTML, insertAdjacentHTML, document.write), sets no attribute that could carry script or a foreign
address except links from the route helper, and passes action arguments as JSON (ADR-0164); every action an element names
exists in ACTIONS; nothing is evaluated as code; the UI loads nothing from another origin. Routes (ADR-0163): every view
has a route, links point only to known views, the tabs before the redesign map to views, all requests stay below the
page's own path. Changes (ADR-0165): one save button, confirmations in the page's dialog, never window.confirm/alert.
Language: every text the script or the page shows in German has an English entry, and the table holds nothing unused.
Synthetic values only."""
import base64
import json
import os
import re
import sys
import unittest

from aiohttp.test_utils import TestClient, TestServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "router"))
from skirnir_router import app, auth, browser_headers, config, state  # noqa: E402

UI = os.path.join(HERE, "..", "router", "ui.html")
UI_JS = os.path.join(HERE, "..", "router", "ui.js")
UI_CSS = os.path.join(HERE, "..", "router", "ui.css")
PASSWORD = "synthetic-operator-password"
FOREIGN = "https://foreign.example.invalid"


def basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


class HeaderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.previous = state.CFG, state.CLIENT_AUTH_MODE
        cfg = config.Config(os.path.join(HERE, "..", "router", "config.example.yaml"), use_overrides=False)
        cfg.control_users = {"operator": auth.hash_password(PASSWORD, iterations=1000)}
        cfg.client_auth = {"mode": "enforce", "audit_log": None, "clients": {}}
        state.CFG, state.CLIENT_AUTH_MODE = cfg, None
        api, ctl = app.build_apps()
        self.api, self.ctl = TestClient(TestServer(api)), TestClient(TestServer(ctl))
        await self.api.start_server()
        await self.ctl.start_server()

    async def asyncTearDown(self):
        await self.api.close()
        await self.ctl.close()
        state.CFG, state.CLIENT_AUTH_MODE = self.previous

    def assert_control_headers(self, r, where):
        csp = r.headers.get("Content-Security-Policy", "")
        for part in ("frame-ancestors 'none'", "connect-src 'self'", "object-src 'none'", "base-uri 'none'", "default-src 'self'"):
            self.assertIn(part, csp, where)
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY", where)
        self.assert_common(r, where)

    def assert_common(self, r, where):
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff", where)
        self.assertEqual(r.headers.get("Referrer-Policy"), "no-referrer", where)
        self.assertFalse([h for h in r.headers if h.lower().startswith("access-control-")], f"{where}: no CORS header")

    async def test_control_port_headers(self):
        auth_header = {"Authorization": basic("operator", PASSWORD), "Origin": FOREIGN}
        for path in ("/", "/ui.js", "/ui.css", "/admin/state"):
            r = await self.ctl.get(path, headers=auth_header)
            await r.read()
            self.assertEqual(r.status, 200, path)
            self.assert_control_headers(r, path)
        for path in ("/admin/state", "/ui.js", "/ui.css"):   # rejected: no login, no script or style sheet either
            r = await self.ctl.get(path, headers={"Origin": FOREIGN})
            self.assertEqual(r.status, 401, path)
            self.assert_control_headers(r, f"refusal {path}")
        r = await self.ctl.options("/admin/state", headers={"Origin": FOREIGN, "Access-Control-Request-Method": "POST"})
        self.assert_control_headers(r, "preflight")

    async def test_script_is_served_as_a_file_without_cache(self):
        r = await self.ctl.get("/ui.js", headers={"Authorization": basic("operator", PASSWORD)})
        body = await r.text()
        self.assertEqual(r.status, 200)
        self.assertTrue(r.headers.get("Content-Type", "").startswith("text/javascript"), r.headers.get("Content-Type"))
        self.assertEqual(r.headers.get("Cache-Control"), "no-store", "page and script always from the same installation")
        self.assertIn("const ACTIONS = {", body)

    async def test_style_sheet_is_served_as_a_file_without_cache(self):
        r = await self.ctl.get("/ui.css", headers={"Authorization": basic("operator", PASSWORD)})
        body = await r.text()
        self.assertEqual(r.status, 200)
        self.assertTrue(r.headers.get("Content-Type", "").startswith("text/css"), r.headers.get("Content-Type"))
        self.assertEqual(r.headers.get("Cache-Control"), "no-store", "page and style sheet always from the same installation")
        self.assertIn(".pal0 {", body)

    def test_policy_runs_only_the_routers_own_scripts_and_styles(self):
        directives = dict(d.strip().split(" ", 1) for d in browser_headers.CONTROL_CSP.split(";"))
        self.assertEqual(directives["script-src"], "'self'", "no 'unsafe-inline', no 'unsafe-eval', no other source")
        self.assertEqual(directives["style-src"], "'self'", "no 'unsafe-inline' for styles either (ADR-0130)")
        self.assertEqual(directives["default-src"], "'self'")
        self.assertNotIn("'unsafe-eval'", browser_headers.CONTROL_CSP)
        self.assertNotIn("'unsafe-inline'", browser_headers.CONTROL_CSP)

    async def test_api_port_headers(self):
        r = await self.api.post("/api/chat", json={"model": "x", "messages": []}, headers={"Origin": FOREIGN})
        await r.read()
        self.assertEqual(r.status, 401)
        self.assert_common(r, "api refusal")
        self.assertNotIn("Content-Security-Policy", r.headers, "the API port serves no UI")


# onclick=, onerror="...", oninput = '...' as an attribute; not a variable such as `const onNodes = ...`
INLINE_HANDLER = re.compile(r"\son[a-z]+=|\son[a-z]+\s*=\s*[\"']")
# style="..." / style='...' as an attribute; not CSSOM such as `el.style.width = ...`
INLINE_STYLE = re.compile(r"\sstyle\s*=\s*[\"'`$]")
# a JavaScript string literal on one line ('...' or "..."); template literals are not translation keys
STRING = re.compile(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"")
# names the static frame keeps in every language
SAME_IN_EVERY_LANGUAGE = {"Skirnir", "DE", "EN", "Clients", "Cloud", "System", "OK"}


def literal(match):
    return (match.group(1) if match.group(1) is not None else match.group(2)).replace("\\'", "'")


def expression(text, start):
    """The expression that starts at text[start], up to the comma or bracket that ends it (strings skipped)."""
    depth, i, out = 0, start, []
    while i < len(text):
        c = text[i]
        if c in "'\"`":
            j = i + 1
            while text[j] != c:
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif c == "," and depth == 0:
            break
        out.append(c)
        i += 1
    return "".join(out)


class UiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(UI, encoding="utf-8") as f:
            cls.ui = f.read()
        with open(UI_JS, encoding="utf-8") as f:
            cls.js = f.read()
        with open(UI_CSS, encoding="utf-8") as f:
            cls.css = f.read()
        body = re.search(r"\nconst ACTIONS = \{\n(.*?)\n\};\n", cls.js, re.S)
        cls.actions = set(re.findall(r"^  (\w+): ", body.group(1), re.M)) if body else set()
        start = cls.js.index("\nconst I18N_EN = {")
        end = cls.js.index("\n};\n", start)
        cls.code = cls.js[:start] + cls.js[end:]   # the script without its translation table
        table = cls.js[cls.js.index("\n", start + 1) + 1:end]
        cls.table = {json.loads(k): json.loads(v) for k, v in re.findall(r'^  ("(?:[^"\\]|\\.)*"): ("(?:[^"\\]|\\.)*"),$', table, re.M)}
        cls.table_lines = len(table.strip().splitlines())
        views = re.search(r"const VIEWS = \[([^\]]*)\];", cls.js)
        cls.views = re.findall(r"'(\w+)'", views.group(1)) if views else []

    def test_no_inline_script_and_no_inline_handler(self):
        self.assertEqual(INLINE_HANDLER.findall(self.ui), [], "ui.html: no inline event handler")
        self.assertEqual(re.findall(r"<script(?![^>]*\ssrc=)[^>]*>", self.ui), [], "ui.html: no inline script")
        self.assertEqual(re.findall(r'<script src="([^"]+)"', self.ui), ["ui.js"])
        self.assertEqual(INLINE_HANDLER.findall(self.js), [], "ui.js builds no markup with an inline handler")
        self.assertNotIn("<script", self.js, "ui.js builds no script element")
        for code in ("eval(", "new Function", "javascript:", "setTimeout('", 'setTimeout("', "setTimeout(`"):
            self.assertNotIn(code, self.js, f"nothing is evaluated as code: {code}")

    def test_markup_is_built_from_nodes(self):
        # ADR-0164: text from the router or the operator only ever becomes a text node or an attribute value.
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "DOMParser", "createContextualFragment"):
            self.assertEqual(self.code.count(sink), 0, f"ui.js parses no markup: {sink}")
        h = re.search(r"\nfunction h\(tag, a, \.\.\.kids\) \{\n(.*?)\n\}\n", self.js, re.S)
        self.assertIsNotNone(h, "instrument: h() found")
        forbidden = re.search(r"const FORBIDDEN_ATTR = /\^\((.*)\)\$/i;", self.js)
        self.assertIsNotNone(forbidden, "h() refuses attributes that could carry script or a foreign address")
        refused = forbidden.group(1).split("|")
        for name in ("on.*", "style", "href", "src", "srcdoc", "action", "formaction", "xlink:href"):
            self.assertIn(name, refused, f"FORBIDDEN_ATTR covers {name}")
        body = h.group(1)
        self.assertLess(body.index("FORBIDDEN_ATTR.test(k)"), body.index("el.setAttribute(k,"),
                        "the refusal comes before the generic attribute")
        self.assertIn("el.setAttribute('href', href(...v));", body, "the only link is a route built by href()")
        self.assertIn("el.dataset.args = JSON.stringify(v.slice(1));", body, "action arguments are JSON in data-args")
        self.assertIn("else el.append(c instanceof Node ? c : document.createTextNode(String(c)));", self.js,
                      "every child string is a text node")
        # attributes set with a computed name: in h() (after the refusal), in morph() (copying h()'s output) and when the
        # static frame is translated (a fixed list of three label attributes)
        computed = re.findall(r"[^\n]*setAttribute\((?!['\"])[^\n]*", self.js)
        self.assertEqual(len(computed), 3, "setAttribute with a computed name only in h(), morph() and translateDom()")
        self.assertIn("else el.setAttribute(k, v === true ? '' : String(v));", computed[1] if len(computed) > 1 else "")
        self.assertIn("for (const at of n.attributes) if (o.getAttribute(at.name) !== at.value) o.setAttribute(at.name, at.value);",
                      self.js)
        self.assertIn("for (const a of ['title', 'placeholder', 'aria-label']) if (n.hasAttribute(a)) n.setAttribute(a, ", self.js)
        literal_names = re.findall(r"setAttribute\('([^']+)'", self.js)
        self.assertGreater(len(literal_names), 3, "instrument: setAttribute with a literal name")
        bad = [n for n in literal_names if re.fullmatch(forbidden.group(1), n, re.I) and n != "href"]
        self.assertEqual(bad, [], "no script-capable attribute is set directly")
        self.assertEqual(self.js.count("setAttribute('href'"), 1, "href only from h()'s route")
        self.assertEqual(re.findall(r"\.href\s*=|\.src\s*=", self.js), [], "no link or source set as a property")
        self.assertEqual(re.findall(r"\bhref:", self.code), [], "links are given as route: [...], never as a ready address")
        self.assertEqual(re.findall(r'data-args="', self.ui), [], "static markup passes one string with data-arg")

    def test_every_named_action_exists(self):
        self.assertGreater(len(self.actions), 30, "instrument: ACTIONS parsed")
        named = set(re.findall(r'data-(?:click|change|input)="(\w+)"', self.ui))
        named |= set(re.findall(r"\b(?:click|change|input): \['(\w+)'", self.js))
        self.assertGreater(len(named), 30, "instrument: actions named in the markup")
        self.assertEqual(sorted(named - self.actions), [], "an element names an action that does not exist")
        self.assertEqual(sorted(self.actions - named), [], "ACTIONS holds an action no element names")

    def test_one_capturing_listener_per_event_type(self):
        self.assertIn("for (const type of ['click', 'change', 'input'])", self.js)
        self.assertIn("ev.composedPath()", self.js)
        self.assertIn("if (!Object.hasOwn(ACTIONS, name))", self.js, "only listed actions, nothing inherited")
        self.assertRegex(self.js, r"\}, true\);\n\}", "the listener runs in the capture phase")

    def test_routes(self):
        # ADR-0163: every view has a route and a function; links name only known views; old bookmarks still land.
        self.assertGreater(len(self.views), 10, "instrument: VIEWS parsed")
        fns = re.search(r"const VIEW_FN = \{(.*?)\};", self.js, re.S)
        self.assertEqual(sorted(re.findall(r"(\w+): view\w+", fns.group(1))), sorted(self.views), "one function per view")
        legacy = dict(re.findall(r"(\w+): '(\w+)'", re.search(r"const LEGACY = \{([^}]*)\}", self.js).group(1)))
        self.assertEqual(sorted(legacy), ["agenten", "einstellungen", "katalog", "rollen", "uebersicht"], "tabs before ADR-0163")
        self.assertEqual(sorted(set(legacy.values()) - set(self.views)), [], "an old tab maps to a view")
        nav_of = dict(re.findall(r"(\w+): '(\w+)'", re.search(r"const NAV_OF = \{([^}]*)\}", self.js).group(1)))
        self.assertEqual(sorted((set(nav_of) | set(nav_of.values())) - set(self.views)), [], "NAV_OF names views")
        targets = re.findall(r"(?:route: \[|link\(\[|(?<![\w.])go\(|(?<![\w.])href\()'(\w+)'", self.js)
        targets += re.findall(r'href="#(\w+)"', self.ui)
        self.assertGreater(len(targets), 30, "instrument: links found")
        self.assertEqual(sorted(set(targets) - set(self.views)), [], "a link points to a view that does not exist")
        area = re.search(r"const AREA_LABEL = \{(.*?)\};", self.js).group(1)
        self.assertEqual(sorted(set(re.findall(r"(\w+): \(\)", area)) - set(self.views)), [], "save bar links name views")
        parse = re.search(r"\nfunction parseHash\(hash\) \{\n(.*?)\n\}\n", self.js, re.S).group(1)
        self.assertLess(parse.index(".test(arg)"), parse.index("decodeURIComponent(arg)"), "a malformed escape is checked first")
        self.assertIn("if (!VIEWS.includes(view)) view = 'overview';", parse, "an unknown route shows the start page")

    def test_clients_are_compared_in_a_table_and_edited_in_their_view(self):
        # ADR-0178: #clients is a table with one row per client and no setting inputs; #client/<name> edits one client.
        def body(name):
            m = re.search(r"\nfunction " + name + r"\([^)]*\) \{\n(.*?)\n\}\n", self.js, re.S)
            self.assertIsNotNone(m, f"instrument: {name}() found")
            return m.group(1)
        fns = dict(re.findall(r"(\w+): (view\w+)", re.search(r"const VIEW_FN = \{(.*?)\};", self.js, re.S).group(1)))
        self.assertEqual((fns.get("clients"), fns.get("client")), ("viewClients", "viewClient"))
        listing, row, detail = body("viewClients"), body("clientRow"), body("viewClient")
        for name, text in (("viewClients", listing), ("clientRow", row)):
            for editor in ("settingRow", "settingInput", "setChange", "change: ["):
                self.assertNotIn(editor, text, f"{name}: the table only shows, the client view edits ({editor})")
        self.assertIn("clientItems(name).map(settingRow)", detail, "the client view edits the client's settings")
        self.assertIn("h('table', { class: 'ctable' }", listing)
        self.assertIn("h('tr', { sec: 'c:' + name }", row, "one row per client, keyed for the refresh")
        cols = re.search(r"const CLIENT_COLS = \(\) => \[(.*?)\];", self.js)
        self.assertIsNotNone(cols, "instrument: CLIENT_COLS found")
        count = len(STRING.findall(cols.group(1)))
        self.assertEqual(count, 8, "instrument: eight columns")
        self.assertEqual(re.findall(r"\btd\(L(\d)\b", row), [str(i) for i in range(1, count + 1)],
                         "every column has exactly one cell, in order")
        self.assertIn("const td = (label, ...kids) => h('td', { 'data-label': label }, h('div', null, ...kids));", self.js,
                      "each cell carries its column name for the phone layout, its content in one block")
        phone = self.css[self.css.index("@media (max-width: 720px) {"):]
        phone = phone[:phone.index("\n}\n")]
        self.assertIn(".ctable thead { display:none; }", phone, "at phone width the header row gives way to labels")
        self.assertRegex(phone, r"\.ctable td::before \{ content:attr\(data-label\);", "each value shows its column name")

    def test_nodes_roles_and_models_are_compared_in_tables_and_acted_on_in_their_views(self):
        # ADR-0186: as the clients (ADR-0178), the lists of nodes, roles and models are tables that only show, one row per
        # object keyed for the refresh, every column one cell in order; editors and actions live in the object's view.
        def body(name):
            m = re.search(r"\nfunction " + name + r"\([^)]*\) \{\n(.*?)\n\}\n", self.js, re.S)
            self.assertIsNotNone(m, f"instrument: {name}() found")
            return m.group(1)
        fns = dict(re.findall(r"(\w+): (view\w+)", re.search(r"const VIEW_FN = \{(.*?)\};", self.js, re.S).group(1)))
        for listing, detail, cols, row, key, count in (("nodes", "node", "NODE_COLS", "nodeRow", "n", 5),
                                                         ("roles", "role", "ROLE_COLS", "roleRow", "r", 6),
                                                         ("models", "model", "MODEL_COLS", "modelRow", "m", 9)):
            view = fns.get(listing)
            self.assertIsNotNone(view, f"instrument: #{listing} has a view")
            self.assertNotEqual(fns.get(detail), view, f"#{detail} has its own view, not the list scrolled")
            text, line = body(view), body(row)
            self.assertIn("h('table', { class: 'ctable' }", text, f"{view}: a table with the phone layout")
            self.assertIn("h('tbody', null, ", text.replace("h('tbody', { sec: 'b' }, ", "h('tbody', null, "))
            self.assertIn(f"h('tr', {{ sec: '{key}:' + ", line, f"{row}: one row per object, keyed for the refresh")
            for editor in ("h('input'", "h('select'", "h('button'", "change: [", "click: ["):
                self.assertNotIn(editor, line, f"{row}: the table only shows, the object's view acts ({editor})")
            m = re.search(r"const " + cols + r" = \(\) => \[(.*?)\];", self.js)
            self.assertIsNotNone(m, f"instrument: {cols} found")
            self.assertEqual(len(STRING.findall(m.group(1))), count, f"instrument: {count} columns")
            cells = re.findall(r"\btd\(L(\d)\b", line)
            self.assertEqual(sorted(set(cells)), [str(i) for i in range(1, count + 1)], f"{row}: every column has a cell")
        role = body("viewRole")
        self.assertIn("roleCard(name, CFG.roles[name], false)", role, "the role view holds the tier editor")
        self.assertIn("name = name.replace(/:latest$/, '');", role.split("\n")[0], "a link with the client's :latest finds the role")
        self.assertIn("ns.join('/')", self.js, "a model in several tiers of one role names the role once")
        model = body("viewModel")
        for action in ("click: ['measure', m]", "click: ['bench', m]", "change: ['modelField', m, k]"):
            self.assertIn(action, model, f"the model view measures, benchmarks and edits prices ({action})")
        self.assertNotIn("nodeCard(", body("viewNodes"), "the node list is not a grid of cards")

    def test_requests_stay_below_the_page(self):
        # ADR-0153/0157: the page may sit under a proxy prefix or base path; every request is relative to it.
        self.assertEqual(self.js.count("fetch("), 1, "one place sends requests")
        self.assertIn("r = await fetch(BASE + path, opts);", self.js)
        self.assertIn("const BASE = location.pathname.replace(/\\/[^/]*$/, '');", self.js)
        paths = re.findall(r"(?<![\w.])(?:api|post|put|fetchInto)\((?:'\w+', )?['`](/[^'`]*)['`]", self.js)
        self.assertGreater(len(paths), 5, "instrument: request paths found")
        self.assertEqual([p for p in paths if not p.startswith(("/admin/", "/metrics"))], [], "only the control API")
        self.assertEqual(re.findall(r"location\.(?:href|assign|replace)\s*[=(]", self.js), [], "the page never leaves itself")

    def test_changes_are_confirmed_in_the_page(self):
        # ADR-0165: one save button; destructive steps ask in the page's own dialog, never with window.confirm/alert/prompt.
        self.assertEqual(re.findall(r"(?<![\w.])(?:window\.)?(?:confirm|alert|prompt)\(", self.code), [], "no browser dialog")
        self.assertEqual(len(re.findall(r'data-click="save"', self.ui)) + len(re.findall(r"click: \['save'", self.js)), 1,
                         "exactly one save button")
        self.assertRegex(self.ui, r'<dialog id="dlg"[^>]*>\s*<form method="dialog">', "confirmation in the page's dialog")
        self.assertRegex(self.ui, r'id="notices" aria-live="polite"', "notices are announced")
        self.assertIn("dlg.showModal();", self.js)
        self.assertIn("addEventListener('beforeunload'", self.js, "unsaved changes are not lost by leaving silently")

    def test_every_text_has_a_translation(self):
        # The same rule that builds the table: the first argument of t()/tn() (or a branch of a conditional in it), the
        # labels of two tables translated where they are used, and the static frame's texts and labels.
        keys = []
        for m in re.finditer(r"(?<![\w.])tn?\(", self.code):
            arg = expression(self.code, m.end())
            for s in STRING.finditer(arg):
                if arg.strip() == s.group(0) or arg[:s.start()].rstrip().endswith(("?", ":")):
                    keys.append(literal(s))
        for name in ("OLLAMA_UNMANAGED", "THEME_LABEL"):
            block = re.search(name + r" = \{(.*?)\n?\};", self.code, re.S).group(1)
            keys += [literal(s) for s in STRING.finditer(block) if not re.fullmatch(r"[a-z_]+", literal(s))]
        page = self.ui.split("<body>", 1)[1]
        keys += re.findall(r'(?:title|aria-label|placeholder)="([^"]+)"', page)
        keys += [re.sub(r"\s+", " ", m.replace("&amp;", "&")).strip() for m in re.findall(r">([^<>]+)<", page)]
        keys = {k for k in keys if k and k not in SAME_IN_EVERY_LANGUAGE}
        self.assertGreater(len(keys), 400, "instrument: texts found")
        self.assertEqual(self.table_lines, len(self.table), "every line of the table is one parsed entry")
        self.assertEqual(sorted(keys - set(self.table)), [], "a German text has no English translation")
        self.assertEqual(sorted(set(self.table) - keys), [], "the table holds a text nothing shows")
        for k, v in self.table.items():
            self.assertEqual(sorted(re.findall(r"\{\w+\}", k)), sorted(re.findall(r"\{\w+\}", v)), f"placeholders: {k}")

    def test_no_inline_style(self):
        # The same patterns find the style element and the 52 style attributes of ui.html/ui.js before ADR-0130.
        for name, text in (("ui.html", self.ui), ("ui.js", self.js)):
            self.assertEqual(INLINE_STYLE.findall(text), [], f"{name}: no style attribute, also not in built markup")
            self.assertEqual(re.findall(r"<style\b", text), [], f"{name}: no style element")
        self.assertEqual(re.findall(r"setAttribute\(\s*['\"`]style", self.js), [], "no style attribute set by script")
        self.assertEqual(re.findall(r'<link rel="stylesheet" href="([^"]+)">', self.ui), ["ui.css"], "one style sheet")

    def test_utility_and_palette_classes_are_defined(self):
        used = set()
        for value in re.findall(r'class="([^"]*)"', self.ui):
            used.update(value.split())
        for m in re.finditer(r"\bclass: ", self.js):   # h('div', { class: 'a b' }) and { class: ['a', x && 'b'] }
            for s in STRING.finditer(expression(self.js, m.end())):
                used.update(literal(s).split())
        self.assertGreater(len(used), 40, "instrument: classes found")
        defined = set(re.findall(r"^\.([\w-]+) \{[^}]*!important; \}$", self.css, re.M))
        self.assertGreater(len(defined), 15, "instrument: utility classes parsed")
        utility = {c for c in used if re.fullmatch(r"(?:w|fs|fw|mt|mb|ml|m)-[\w-]+|span-all|flex-row-4|acc|nowrap", c)}
        self.assertGreater(len(utility), 3, "instrument: utility classes used")
        self.assertEqual(sorted(utility - defined), [], "a utility class the markup uses is not defined in ui.css")
        pal_js = re.findall(r"'(#[0-9a-fA-F]{6})'", re.search(r"const PAL = \[([^\]]*)\];", self.js).group(1))
        pal_css = re.findall(r"^\.pal(\d+) \{ color:(#[0-9a-fA-F]{6}) !important; \}$", self.css, re.M)
        self.assertEqual([c for _, c in pal_css], pal_js, "the legend classes have the colours the charts draw with")
        self.assertEqual([int(i) for i, _ in pal_css], list(range(len(pal_js))))
        self.assertIn("const palClass = i => `pal${i % PAL.length}`;", self.js)

    def test_ui_loads_nothing_from_elsewhere(self):
        for name, text in (("ui.html", self.ui), ("ui.js", self.js)):
            self.assertEqual(re.findall(r'(?:src|href)="https?://', text), [], f"{name}: only the router's own origin")
            self.assertEqual(re.findall(r"https?://(?!www\.w3\.org/)", text), [], f"{name}: no address of another origin")
        self.assertEqual(re.findall(r"url\(|@import", self.css), [], "ui.css loads nothing")
        self.assertNotIn("connect-src 'self' https:", browser_headers.CONTROL_CSP)


if __name__ == "__main__":
    unittest.main(verbosity=1)
