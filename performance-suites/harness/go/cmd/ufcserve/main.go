// Command ufcserve serves local UFC files to the provider in the JSON:API
// envelope of the agentless CDN, so that the SDK loads them through its real
// agentless poll and parse path. It merges the flags of all files, sets an
// ETag and answers If-None-Match with 304, so later polls do not parse again.
//
// Usage: ufcserve -addr :8080 -env bench-small small.json workflows.json
package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"flag"
	"log"
	"net/http"
	"os"
	"sync/atomic"
)

func main() {
	addr := flag.String("addr", ":8080", "listen address")
	env := flag.String("env", "local", "environment name in the envelope")
	flag.Parse()

	flags := map[string]json.RawMessage{}
	createdAt := "2026-12-11T00:00:00.000Z"
	for _, path := range flag.Args() {
		b, err := os.ReadFile(path)
		if err != nil {
			log.Fatal(err)
		}
		var u struct {
			CreatedAt string                     `json:"createdAt"`
			Flags     map[string]json.RawMessage `json:"flags"`
		}
		if err := json.Unmarshal(b, &u); err != nil {
			log.Fatalf("%s: %v", path, err)
		}
		for k, v := range u.Flags {
			flags[k] = v
		}
		if u.CreatedAt != "" {
			createdAt = u.CreatedAt
		}
	}
	body, err := json.Marshal(map[string]any{"data": map[string]any{
		"type": "universal-flag-configuration", "id": *env,
		"attributes": map[string]any{
			"createdAt": createdAt, "format": "SERVER",
			"environment": map[string]any{"name": *env}, "flags": flags,
		},
	}})
	if err != nil {
		log.Fatal(err)
	}
	sum := sha256.Sum256(body)
	etag := `"` + hex.EncodeToString(sum[:8]) + `"`
	var full, notModified atomic.Int64
	log.Printf("serving %d flags, %d bytes, etag %s", len(flags), len(body), etag)

	http.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("ETag", etag)
		if r.Header.Get("If-None-Match") == etag {
			notModified.Add(1)
			w.WriteHeader(http.StatusNotModified)
			return
		}
		full.Add(1)
		w.Header().Set("Content-Type", "application/vnd.api+json")
		_, _ = w.Write(body)
		log.Printf("200 response %d (304 so far: %d)", full.Load(), notModified.Load())
	})
	log.Fatal(http.ListenAndServe(*addr, nil))
}
