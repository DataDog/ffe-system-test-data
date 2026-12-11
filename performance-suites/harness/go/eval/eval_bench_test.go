// Package eval benchmarks flag evaluation through the OpenFeature client with
// the Datadog provider loaded from the agentless CDN.
//
// Environment:
//
//	WORKFLOWS_YAML   path to performance-suites/workflows.yaml (required)
//	EXPECTED_JSON    expected variants from prepare_local.py (offline runs)
//	PERCALL_OUT      file for per-call samples (TestPerCallSamples only)
//	PERCALL_N        per-call samples per case (default 200000)
//	DD_FEATURE_FLAGS_EXPOSURES_DATADOG_LOGGING_ENABLED  "false" turns exposure logging off
//
// TestMain loads the provider once and checks every workflow. A workflow
// whose variant does not match the expectation gets no benchmark number.
package eval

import (
	"encoding/json"
	"fmt"
	"os"
	"runtime"
	"slices"
	"strconv"
	"testing"
	"time"

	ddof "github.com/DataDog/dd-trace-go/v2/openfeature"
	harness "github.com/DataDog/ffe-system-test-data/performance-suites/harness/go"
	of "github.com/open-feature/go-sdk/openfeature"
)

var (
	client  *of.Client
	cases   []harness.Case
	results = map[string]harness.Result{}
)

func TestMain(m *testing.M) {
	wfs, err := harness.LoadWorkflows(os.Getenv("WORKFLOWS_YAML"))
	if err != nil {
		fmt.Fprintln(os.Stderr, "load workflows:", err)
		os.Exit(2)
	}
	cases, err = harness.ApplyExpected(harness.Cases(wfs), os.Getenv("EXPECTED_JSON"))
	if err != nil {
		fmt.Fprintln(os.Stderr, "load expectations:", err)
		os.Exit(2)
	}
	p, err := ddof.NewDatadogProvider(ddof.ProviderConfig{})
	if err == nil {
		err = of.SetProviderAndWait(p)
	}
	if err != nil {
		fmt.Fprintln(os.Stderr, "provider not ready:", err)
		os.Exit(2)
	}
	client = of.NewClient("perf-eval")
	for _, c := range cases {
		r := harness.Check(client, c)
		results[c.Name()] = r
		b, _ := json.Marshal(r)
		fmt.Fprintln(os.Stderr, "correctness:", string(b))
	}
	os.Exit(m.Run())
}

// benchCases returns the cases with a benchmark: the matching context of
// every workflow and the non-matching context of the layered workflow, whose
// purpose is the no-match path.
func benchCases() []harness.Case {
	var out []harness.Case
	for _, c := range cases {
		if c.ContextName == "matching" || c.Workflow.Key == "bench-wf-layered-no-match" {
			out = append(out, c)
		}
	}
	return out
}

func warm(eval harness.Evaluator) {
	for range 10000 {
		eval()
	}
}

func BenchmarkWorkflow(b *testing.B) {
	for _, c := range benchCases() {
		b.Run(c.Name(), func(b *testing.B) {
			if r := results[c.Name()]; !r.OK {
				b.Skipf("correctness mismatch: expected %q, got %q (error %q)", r.Expected, r.Variant, r.Error)
			}
			eval := harness.NewEvaluator(client, c)
			warm(eval)
			b.ReportAllocs()
			b.ResetTimer()
			for b.Loop() {
				eval()
			}
		})
	}
}

type percall struct {
	Case        string  `json:"case"`
	N           int     `json:"n"`
	TimerNs     float64 `json:"timer_overhead_ns"`
	P50Ns       float64 `json:"p50_ns"`
	P90Ns       float64 `json:"p90_ns"`
	P99Ns       float64 `json:"p99_ns"`
	P999Ns      float64 `json:"p999_ns"`
	MaxNs       float64 `json:"max_ns"`
	MeanNs      float64 `json:"mean_ns"`
	AllocsPerOp float64 `json:"allocs_per_op"`
	BytesPerOp  float64 `json:"bytes_per_op"`
	Skipped     string  `json:"skipped,omitempty"`
}

func pct(s []int64, q float64) float64 {
	i := int(q * float64(len(s)-1))
	return float64(s[i])
}

// TestPerCallSamples times every call on its own with time.Now. The timer
// overhead is measured with an empty call and reported, not subtracted.
func TestPerCallSamples(t *testing.T) {
	outPath := os.Getenv("PERCALL_OUT")
	if outPath == "" {
		t.Skip("PERCALL_OUT not set")
	}
	n := 200000
	if v, err := strconv.Atoi(os.Getenv("PERCALL_N")); err == nil && v > 0 {
		n = v
	}
	samples := make([]int64, n)
	timer := func(eval harness.Evaluator) []int64 {
		for i := range samples {
			s := time.Now()
			eval()
			samples[i] = int64(time.Since(s))
		}
		c := slices.Clone(samples)
		slices.Sort(c)
		return c
	}
	empty := timer(func() {})
	timerNs := pct(empty, 0.5)

	var out []percall
	for _, c := range benchCases() {
		pc := percall{Case: c.Name(), N: n, TimerNs: timerNs}
		if r := results[c.Name()]; !r.OK {
			pc.Skipped = fmt.Sprintf("correctness mismatch: expected %q, got %q", r.Expected, r.Variant)
			out = append(out, pc)
			continue
		}
		eval := harness.NewEvaluator(client, c)
		warm(eval)
		runtime.GC()
		var m0, m1 runtime.MemStats
		runtime.ReadMemStats(&m0)
		s := timer(eval)
		runtime.ReadMemStats(&m1)
		var sum int64
		for _, v := range s {
			sum += v
		}
		pc.P50Ns, pc.P90Ns, pc.P99Ns, pc.P999Ns = pct(s, 0.5), pct(s, 0.9), pct(s, 0.99), pct(s, 0.999)
		pc.MaxNs = float64(s[len(s)-1])
		pc.MeanNs = float64(sum) / float64(n)
		pc.AllocsPerOp = float64(m1.Mallocs-m0.Mallocs) / float64(n)
		pc.BytesPerOp = float64(m1.TotalAlloc-m0.TotalAlloc) / float64(n)
		out = append(out, pc)
	}
	b, _ := json.MarshalIndent(out, "", "  ")
	if err := os.WriteFile(outPath, b, 0o644); err != nil {
		t.Fatal(err)
	}
}
