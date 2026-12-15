package main

import (
	"crypto/ed25519"
	"crypto/mldsa"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// The hybrid update signature (ADR-0213): with update.mldsa_public_keys an order needs the Ed25519 signature AND an
// ML-DSA-65 signature over the same manifest bytes. Each half alone, a missing or foreign ML-DSA signature, and a
// malformed key are refused.

func mldsaKey(t *testing.T) *mldsa.PrivateKey {
	t.Helper()
	sk, err := mldsa.GenerateKey(mldsa.MLDSA65())
	if err != nil {
		t.Fatal(err)
	}
	return sk
}

func b64(b []byte) string { return base64.StdEncoding.EncodeToString(b) }

// hybridOrder signs like agent_keys.py with both keys: Ed25519 and ML-DSA-65 (pure, empty context) over the manifest.
func hybridOrder(t *testing.T, ed ed25519.PrivateKey, pq *mldsa.PrivateKey, ver, file, sum string) UpdateOrder {
	t.Helper()
	o := signedOrder(t, ed, ver, file, sum)
	sig, err := pq.Sign(nil, []byte(o.Manifest), nil)
	if err != nil {
		t.Fatal(err)
	}
	o.SignatureMLDSA65 = b64(sig)
	return o
}

func TestUpdaterHybridSignature(t *testing.T) {
	edPub, edPriv, _ := ed25519.GenerateKey(rand.Reader)
	pq, otherPQ := mldsaKey(t), mldsaKey(t)
	sum := hex.EncodeToString(sha256.New().Sum(nil))
	file := "skirnir-agent-9.9.9-test"
	cfg := UpdateCfg{PublicKey: b64(edPub), MLDSAPublicKeys: []string{b64(pq.PublicKey().Bytes())}}
	u := newUpdater(cfg, "", nil)

	good := hybridOrder(t, edPriv, pq, "9.9.9", file, sum)
	if f, err := u.verifyOrder(good); err != nil || f.Name != file {
		t.Fatalf("a hybrid-signed order must be accepted: %v", err)
	}
	missing := good
	missing.SignatureMLDSA65 = ""
	if _, err := u.verifyOrder(missing); err == nil || !strings.Contains(err.Error(), "ML-DSA-65 signature missing") {
		t.Fatalf("an order with the Ed25519 signature alone must be refused: %v", err)
	}
	if _, err := u.verifyOrder(hybridOrder(t, edPriv, otherPQ, "9.9.9", file, sum)); err == nil ||
		!strings.Contains(err.Error(), "ML-DSA-65 signature invalid") {
		t.Fatalf("an ML-DSA signature by an untrusted key must be refused: %v", err)
	}
	swapped := good
	swapped.SignatureMLDSA65 = hybridOrder(t, edPriv, pq, "9.9.8", file, sum).SignatureMLDSA65 // over another manifest
	if _, err := u.verifyOrder(swapped); err == nil || !strings.Contains(err.Error(), "ML-DSA-65 signature invalid") {
		t.Fatalf("an ML-DSA signature over another manifest must be refused: %v", err)
	}
	malformed := good
	malformed.SignatureMLDSA65 = "not base64!"
	if _, err := u.verifyOrder(malformed); err == nil || !strings.Contains(err.Error(), "ML-DSA-65 signature invalid") {
		t.Fatalf("a malformed ML-DSA signature must be refused: %v", err)
	}
	_, foreignEd, _ := ed25519.GenerateKey(rand.Reader)
	if _, err := u.verifyOrder(hybridOrder(t, foreignEd, pq, "9.9.9", file, sum)); err == nil || !strings.Contains(err.Error(), "Signatur") {
		t.Fatalf("a valid ML-DSA signature must not replace the Ed25519 one: %v", err)
	}

	// rotation: either listed ML-DSA key is enough, as for public_keys
	rot := newUpdater(UpdateCfg{PublicKey: b64(edPub), MLDSAPublicKeys: []string{b64(otherPQ.PublicKey().Bytes()), b64(pq.PublicKey().Bytes())}}, "", nil)
	if _, err := rot.verifyOrder(good); err != nil {
		t.Fatalf("a signature by the second listed ML-DSA key must be accepted: %v", err)
	}
	// without mldsa_public_keys the Ed25519 signature decides, as before; an ML-DSA field is ignored
	plain := newUpdater(UpdateCfg{PublicKey: b64(edPub)}, "", nil)
	ignored := good
	ignored.SignatureMLDSA65 = "not base64!"
	if _, err := plain.verifyOrder(ignored); err != nil {
		t.Fatalf("without mldsa_public_keys the order must be judged by Ed25519 alone: %v", err)
	}
	if _, err := plain.verifyOrder(missing); err != nil {
		t.Fatalf("without mldsa_public_keys an Ed25519-only order stays accepted: %v", err)
	}
}

func TestUpdateRequiredSignatures(t *testing.T) {
	off := false
	if got := (&UpdateCfg{Enabled: &off, MLDSAPublicKeys: []string{"x"}}).requiredSignatures(); got != nil {
		t.Fatalf("updates off: no requirement to report, got %v", got)
	}
	if got := (&UpdateCfg{}).requiredSignatures(); !slices.Equal(got, []string{"ed25519"}) {
		t.Fatalf("default: ed25519, got %v", got)
	}
	if got := (&UpdateCfg{MLDSAPublicKeys: []string{"x"}}).requiredSignatures(); !slices.Equal(got, []string{"ed25519", "mldsa65"}) {
		t.Fatalf("with mldsa_public_keys: ed25519 and mldsa65, got %v", got)
	}
}

func TestConfigChecksMLDSAKeys(t *testing.T) {
	edPub, _, _ := ed25519.GenerateKey(rand.Reader)
	pq := b64(mldsaKey(t).PublicKey().Bytes())
	path := filepath.Join(t.TempDir(), "config.yaml")
	load := func(update string) error {
		text := "node: example-node\nrouter:\n  url: https://router.example.invalid:11435\nupdate:\n" + update
		_ = os.WriteFile(path, []byte(text), 0o600)
		_, err := loadConfig(path)
		return err
	}
	if err := load("  public_key: " + b64(edPub) + "\n  mldsa_public_keys: [" + pq + "]\n"); err != nil {
		t.Fatalf("a hybrid key pair must be accepted: %v", err)
	}
	if err := load("  public_key: " + b64(edPub) + "\n  mldsa_public_keys: [" + pq + ", " + b64(edPub) + "]\n"); err == nil ||
		!strings.Contains(err.Error(), "entry 2") {
		t.Fatalf("an Ed25519 key in mldsa_public_keys must be refused with its position, got %v", err)
	}
	if err := load("  public_key: " + b64(edPub) + "\n  mldsa_public_keys: [\"not base64!\"]\n"); err == nil ||
		!strings.Contains(err.Error(), "entry 1") {
		t.Fatalf("a malformed ML-DSA key must be refused, got %v", err)
	}
	if err := load("  mldsa_public_keys: [" + pq + "]\n"); err == nil || !strings.Contains(err.Error(), "update.public_key") {
		t.Fatalf("ML-DSA keys without an Ed25519 key must be refused (the signature is hybrid), got %v", err)
	}
}

// TestMLDSAVectorFromPython: a signature made by Python's cryptography the way deploy/agent_keys.py signs verifies here,
// and the seed derives the same public key in both implementations (FIPS 204 key generation is deterministic).
func TestMLDSAVectorFromPython(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("testdata", "mldsa65-vector.json"))
	if err != nil {
		t.Fatal(err)
	}
	var v struct {
		SeedHex   string `json:"seed_hex"`
		PublicKey string `json:"public_key"`
		Manifest  string `json:"manifest"`
		Signature string `json:"signature"`
	}
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	seed, _ := hex.DecodeString(v.SeedHex)
	sk, err := mldsa.NewPrivateKey(mldsa.MLDSA65(), seed)
	if err != nil {
		t.Fatal(err)
	}
	if b64(sk.PublicKey().Bytes()) != v.PublicKey {
		t.Fatal("the seed derives another public key in Go than in Python")
	}
	keys, err := (&UpdateCfg{MLDSAPublicKeys: []string{v.PublicKey}}).trustedMLDSAKeys()
	if err != nil {
		t.Fatal(err)
	}
	sig, _ := base64.StdEncoding.DecodeString(v.Signature)
	if !signedByAnyMLDSA(keys, []byte(v.Manifest), sig) {
		t.Fatal("Python's ML-DSA-65 signature does not verify in Go")
	}
	if signedByAnyMLDSA(keys, []byte(strings.Replace(v.Manifest, "9.9.9", "9.9.8", 1)), sig) {
		t.Fatal("instrument: a changed manifest must not verify")
	}
}
