package main

import "strings"

// OllamaEnv: the runtime settings of the Ollama child as a fact (agent 0.39.0, ADR-0162), sent with the heartbeat as
// ollama_env. Ollama reads them from its environment, and they decide how much memory a loaded model needs: Ollama
// 0.40.21 took OLLAMA_NUM_PARALLEL=2 literally, gave each slot the full 196k context, doubled the KV cache and pushed a
// 27B model partly into system RAM - nothing in /api/ps or the heartbeat said why.
//
// The struct is the allowlist: only these names leave the node, never the rest of the environment (which can hold
// tokens and paths). A name that is not set (or set empty, which Ollama treats as unset) is absent. A value is sent as
// the child got it, cut to ollamaEnvMaxLen characters; the router reads and judges it (posture.py).
type OllamaEnv struct {
	NumParallel    string `json:"OLLAMA_NUM_PARALLEL,omitempty"`
	KVCacheType    string `json:"OLLAMA_KV_CACHE_TYPE,omitempty"`
	FlashAttention string `json:"OLLAMA_FLASH_ATTENTION,omitempty"`
	ContextLength  string `json:"OLLAMA_CONTEXT_LENGTH,omitempty"`
}

// ollamaEnvMaxLen: the heartbeat schema's maxLength for each value. None of these settings is longer when it is valid.
const ollamaEnvMaxLen = 64

// ollamaEnvOf: the allowlisted settings in a child's environment as exec.Cmd passes it on (KEY=VALUE; of two entries
// for one name the last counts, as os/exec deduplicates). fold: names are case-insensitive, as on Windows, where
// "ollama_num_parallel" sets the variable Ollama reads.
func ollamaEnvOf(env []string, fold bool) OllamaEnv {
	var e OllamaEnv
	fields := []struct {
		name string
		dst  *string
	}{
		{"OLLAMA_NUM_PARALLEL", &e.NumParallel},
		{"OLLAMA_KV_CACHE_TYPE", &e.KVCacheType},
		{"OLLAMA_FLASH_ATTENTION", &e.FlashAttention},
		{"OLLAMA_CONTEXT_LENGTH", &e.ContextLength},
	}
	for _, kv := range env {
		k, v, ok := strings.Cut(kv, "=")
		if !ok {
			continue
		}
		for _, f := range fields {
			if k == f.name || (fold && strings.EqualFold(k, f.name)) {
				*f.dst = cutRunes(v, ollamaEnvMaxLen)
			}
		}
	}
	return e
}

// ollamaEnv: the settings the child `name` (the Ollama that serves this node, OllamaUpdater.Child) got at its last
// start. false = the agent cannot tell: no such Ollama child (tray app, own service, OpenAI-compatible upstream without a
// standby), or it has not started yet. The router then shows the settings as unknown, never as Ollama's defaults.
func (s *Supervisor) ollamaEnv(name string) (OllamaEnv, bool) {
	if s == nil || name == "" {
		return OllamaEnv{}, false
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	c := s.children[name]
	if c == nil || c.ollamaEnv == nil {
		return OllamaEnv{}, false
	}
	return *c.ollamaEnv, true
}

func cutRunes(s string, n int) string {
	r := []rune(s)
	if len(r) <= n {
		return s
	}
	return string(r[:n])
}
