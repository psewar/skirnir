package main

import (
	"strings"
	"testing"
)

// TestRouterURLMustBeHTTPS (agent 0.44.2, ADR-0192, TM-07): router.url used to accept http:// outside the Linux setup,
// and the tunnel then ran as ws://, unencrypted and without a router certificate, so anyone on the path could read the
// prompts and answers and pose as the router. Now only https:// with a host is accepted; http:// needs
// router.allow_plain_http with the reason, so the exception stays visible in the file and in the start log.
func TestRouterURLMustBeHTTPS(t *testing.T) {
	for _, ok := range []string{
		"router:\n  url: https://router.example.net:11435\n",
		"router:\n  url: https://router.example.net:11435/\n",
		"router:\n  url: https://192.0.2.10:11435\n",
		"router:\n  url: http://127.0.0.1:11435\n  allow_plain_http: router on loopback for a local test\n",
	} {
		c, err := loadConfig(writeCfg(t, ok))
		if err != nil {
			t.Fatalf("%q refused: %v", ok, err)
		}
		if strings.Contains(ok, "http://") != c.Router.plainHTTP() {
			t.Fatalf("%q: plainHTTP %v", ok, c.Router.plainHTTP())
		}
	}
	for body, want := range map[string]string{
		"router:\n  url: http://router.example.net:11435\n":                           "allow_plain_http",
		"router:\n  url: http://127.0.0.1:11435\n":                                    "allow_plain_http",
		"router:\n  url: http://router.example.net:11435\n  allow_plain_http: '  '\n": "allow_plain_http",
		"router:\n  url: ws://router.example.net:11435\n":                             "not an https:// URL",
		"router:\n  url: wss://router.example.net:11435\n":                            "not an https:// URL",
		"router:\n  url: ftp://router.example.net\n":                                  "not an https:// URL",
		"router:\n  url: router.example.net:11435\n":                                  "not an https:// URL",
		"router:\n  url: https://\n":                                                  "not an https:// URL",
		"router:\n  url: 'https:router.example.net'\n":                                "not an https:// URL",
	} {
		if _, err := loadConfig(writeCfg(t, body)); err == nil || !strings.Contains(err.Error(), want) {
			t.Fatalf("%q: want a refusal naming %q, got %v", body, want, err)
		}
	}
}
