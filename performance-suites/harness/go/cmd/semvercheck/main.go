// Command semvercheck checks the SDK's SEMVER_* operators against the
// conditions of a real profile.
//
// It reads every SEMVER_* condition of a UFC file (raw UFC or the JSON:API
// envelope that the CDN serves), makes one probe flag per distinct
// (operator, value) pair with only that condition, and serves the probes
// from a local server to the provider through
// DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_BASE_URL. It evaluates each
// probe with every distinct app_version of a contexts file and compares the
// result with an independent semver comparison. It prints one JSON report.
//
// Usage: semvercheck [-ufc large.ufc.json] -contexts large.jsonl
//
// Without -ufc it downloads the configuration from the managed agentless
// endpoint for DD_SITE and DD_ENV with DD_API_KEY.
package main

import (
	"bufio"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"sort"
	"strconv"
	"strings"

	ddof "github.com/DataDog/dd-trace-go/v2/openfeature"
	of "github.com/open-feature/go-sdk/openfeature"
)

type condition struct {
	Attribute string `json:"attribute"`
	Operator  string `json:"operator"`
	Value     any    `json:"value"`
}

type ufc struct {
	Flags map[string]struct {
		Allocations []struct {
			Rules []struct {
				Conditions []condition `json:"conditions"`
			} `json:"rules"`
		} `json:"allocations"`
	} `json:"flags"`
}

type pair struct{ Op, Value string }

type mismatch struct {
	Operator   string `json:"operator"`
	Value      string `json:"value"`
	AppVersion string `json:"app_version"`
	Expected   bool   `json:"expected_match"`
	Got        bool   `json:"sdk_match"`
	Error      string `json:"error,omitempty"`
}

type report struct {
	SemverConditions int            `json:"semver_conditions"`
	DistinctPairs    int            `json:"distinct_operator_value_pairs"`
	AppVersions      int            `json:"distinct_app_versions"`
	Evaluations      int            `json:"evaluations"`
	Mismatches       int            `json:"mismatches"`
	ByOperator       map[string]int `json:"mismatches_by_operator"`
	Examples         []mismatch     `json:"mismatch_examples"`
}

func main() {
	ufcPath := flag.String("ufc", "", "UFC file")
	ctxPath := flag.String("contexts", "", "contexts JSONL file")
	flag.Parse()

	var raw []byte
	var err error
	if *ufcPath != "" {
		raw, err = os.ReadFile(*ufcPath)
	} else {
		raw, err = download()
	}
	check(err)
	var env struct {
		Data *struct {
			Attributes json.RawMessage `json:"attributes"`
		} `json:"data"`
	}
	if json.Unmarshal(raw, &env) == nil && env.Data != nil {
		raw = env.Data.Attributes
	}
	var u ufc
	check(json.Unmarshal(raw, &u))

	rep := report{ByOperator: map[string]int{}}
	seen := map[pair]bool{}
	var pairs []pair
	for _, f := range u.Flags {
		for _, a := range f.Allocations {
			for _, r := range a.Rules {
				for _, c := range r.Conditions {
					if !strings.HasPrefix(c.Operator, "SEMVER_") {
						continue
					}
					rep.SemverConditions++
					p := pair{c.Operator, fmt.Sprint(c.Value)}
					if !seen[p] {
						seen[p] = true
						pairs = append(pairs, p)
					}
				}
			}
		}
	}
	sort.Slice(pairs, func(i, j int) bool {
		if pairs[i].Op != pairs[j].Op {
			return pairs[i].Op < pairs[j].Op
		}
		return pairs[i].Value < pairs[j].Value
	})
	rep.DistinctPairs = len(pairs)

	versions := appVersions(*ctxPath)
	rep.AppVersions = len(versions)

	body := probeConfig(pairs)
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	check(err)
	go http.Serve(ln, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/vnd.api+json")
		_, _ = w.Write(body)
	}))
	os.Setenv("DD_FEATURE_FLAGS_CONFIGURATION_SOURCE", "agentless")
	os.Setenv("DD_FEATURE_FLAGS_CONFIGURATION_SOURCE_AGENTLESS_BASE_URL", "http://"+ln.Addr().String()+"/config")
	os.Setenv("DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED", "false")
	p, err := ddof.NewDatadogProvider(ddof.ProviderConfig{})
	check(err)
	check(of.SetProviderAndWait(p))
	client := of.NewClient("semvercheck")
	ctx := context.Background()

	for i, pr := range pairs {
		key := fmt.Sprintf("probe-%05d", i)
		for _, v := range versions {
			ec := of.NewEvaluationContext("probe-subject", map[string]any{"app_version": v})
			got, err := client.BooleanValue(ctx, key, false, ec)
			want := reference(pr.Op, v, pr.Value)
			rep.Evaluations++
			if got != want || err != nil {
				rep.Mismatches++
				rep.ByOperator[pr.Op]++
				if len(rep.Examples) < 20 {
					m := mismatch{pr.Op, pr.Value, v, want, got, ""}
					if err != nil {
						m.Error = err.Error()
					}
					rep.Examples = append(rep.Examples, m)
				}
			}
		}
	}
	out, _ := json.MarshalIndent(rep, "", "  ")
	fmt.Println(string(out))
}

func download() ([]byte, error) {
	u := url.URL{Scheme: "https", Host: "ufc-server.ff-cdn." + os.Getenv("DD_SITE"),
		Path:     "/api/v2/feature-flagging/config/rules-based/server",
		RawQuery: url.Values{"dd_env": {os.Getenv("DD_ENV")}}.Encode()}
	req, err := http.NewRequest(http.MethodGet, u.String(), nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("DD-API-KEY", os.Getenv("DD_API_KEY"))
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		return nil, fmt.Errorf("download failed")
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("download status %d", resp.StatusCode)
	}
	return io.ReadAll(resp.Body)
}

func probeConfig(pairs []pair) []byte {
	flags := map[string]any{}
	for i, p := range pairs {
		key := fmt.Sprintf("probe-%05d", i)
		flags[key] = map[string]any{
			"key": key, "enabled": true, "variationType": "BOOLEAN",
			"variations": map[string]any{
				"match":    map[string]any{"key": "match", "value": true},
				"no-match": map[string]any{"key": "no-match", "value": false},
			},
			"allocations": []any{
				map[string]any{
					"key": "probe", "doLog": false,
					"rules":  []any{map[string]any{"conditions": []any{map[string]any{"attribute": "app_version", "operator": p.Op, "value": p.Value}}}},
					"splits": []any{map[string]any{"variationKey": "match", "shards": []any{}}},
				},
				map[string]any{
					"key": "rest", "doLog": false,
					"splits": []any{map[string]any{"variationKey": "no-match", "shards": []any{}}},
				},
			},
		}
	}
	b, err := json.Marshal(map[string]any{"data": map[string]any{
		"type": "universal-flag-configuration", "id": "probe",
		"attributes": map[string]any{
			"createdAt": "2026-12-11T00:00:00.000Z", "format": "SERVER",
			"environment": map[string]any{"name": "probe"}, "flags": flags,
		},
	}})
	check(err)
	return b
}

func appVersions(path string) []string {
	f, err := os.Open(path)
	check(err)
	defer f.Close()
	set := map[string]bool{}
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 1<<20), 1<<26)
	for sc.Scan() {
		var c struct {
			Attributes map[string]any `json:"attributes"`
		}
		if json.Unmarshal(sc.Bytes(), &c) != nil {
			continue
		}
		if v, ok := c.Attributes["app_version"].(string); ok {
			set[v] = true
		}
	}
	// Edge values: a version equal to a common threshold, and versions whose
	// order differs between numeric and text comparison.
	for _, v := range []string{"25.3.0", "25.10.0", "25.9.9", "9.0.0", "100.0.0"} {
		set[v] = true
	}
	out := make([]string, 0, len(set))
	for v := range set {
		out = append(out, v)
	}
	sort.Strings(out)
	return out
}

// reference compares MAJOR.MINOR.PATCH versions as numbers. All versions in
// the profiles have this form.
func reference(op, attr, value string) bool {
	a, okA := parse(attr)
	b, okB := parse(value)
	if !okA || !okB {
		return false
	}
	c := 0
	for i := range 3 {
		if a[i] != b[i] {
			if a[i] < b[i] {
				c = -1
			} else {
				c = 1
			}
			break
		}
	}
	switch op {
	case "SEMVER_EQ":
		return c == 0
	case "SEMVER_NEQ":
		return c != 0
	case "SEMVER_LT":
		return c < 0
	case "SEMVER_LTE":
		return c <= 0
	case "SEMVER_GT":
		return c > 0
	case "SEMVER_GTE":
		return c >= 0
	}
	return false
}

func parse(s string) ([3]int, bool) {
	var v [3]int
	parts := strings.Split(s, ".")
	if len(parts) != 3 {
		return v, false
	}
	for i, p := range parts {
		n, err := strconv.Atoi(p)
		if err != nil || n < 0 {
			return v, false
		}
		v[i] = n
	}
	return v, true
}

func check(err error) {
	if err != nil {
		fmt.Fprintln(os.Stderr, "semvercheck:", err)
		os.Exit(1)
	}
}
