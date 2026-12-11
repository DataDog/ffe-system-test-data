// Command ready measures the time from provider init to READY for one process.
//
// The timer starts before NewDatadogProvider and stops when SetProviderAndWait
// returns without error. The SDK does not expose download or parse marks
// without tracer debug mode, so the command records them as absent and makes
// one separate GET of the same endpoint after READY to record the config bytes
// on the wire. It prints one JSON object to stdout.
package main

import (
	"compress/gzip"
	"crypto/tls"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptrace"
	"net/url"
	"os"
	"runtime"
	"strconv"
	"strings"
	"time"

	ddof "github.com/DataDog/dd-trace-go/v2/openfeature"
	harness "github.com/DataDog/ffe-system-test-data/performance-suites/harness/go"
	of "github.com/open-feature/go-sdk/openfeature"
)

type output struct {
	NewProviderMs  float64          `json:"new_provider_ms"`
	SetAndWaitMs   float64          `json:"set_provider_and_wait_ms"`
	TimeToReadyMs  float64          `json:"time_to_ready_ms"`
	DownloadDoneMs *float64         `json:"download_done_ms"`
	ParseDoneMs    *float64         `json:"parse_done_ms"`
	RSSBytes       int64            `json:"rss_bytes_after_load"`
	HeapAllocBytes uint64           `json:"heap_alloc_bytes_after_load"`
	Probe          *probe           `json:"config_probe,omitempty"`
	ProbeError     string           `json:"config_probe_error,omitempty"`
	Correctness    []harness.Result `json:"correctness"`
	Error          string           `json:"error,omitempty"`
}

type probe struct {
	Status          int     `json:"status"`
	ContentEncoding string  `json:"content_encoding"`
	WireBytes       int64   `json:"wire_bytes"`
	DecodedBytes    int64   `json:"decoded_bytes"`
	TCPConnectMs    float64 `json:"tcp_connect_ms"`
	ConnectMs       float64 `json:"connect_ms"`
	TTFBMs          float64 `json:"ttfb_ms"`
	TotalMs         float64 `json:"total_ms"`
}

func ms(d time.Duration) float64 { return float64(d.Nanoseconds()) / 1e6 }

func main() {
	var out output
	t0 := time.Now()
	p, err := ddof.NewDatadogProvider(ddof.ProviderConfig{})
	tNew := time.Now()
	if err == nil {
		err = of.SetProviderAndWait(p)
	}
	tReady := time.Now()
	out.NewProviderMs = ms(tNew.Sub(t0))
	out.SetAndWaitMs = ms(tReady.Sub(tNew))
	out.TimeToReadyMs = ms(tReady.Sub(t0))
	if err != nil {
		out.Error = err.Error()
		emit(out)
		os.Exit(1)
	}

	runtime.GC()
	var m runtime.MemStats
	runtime.ReadMemStats(&m)
	out.HeapAllocBytes = m.HeapAlloc
	out.RSSBytes = rss()

	if wfPath := os.Getenv("WORKFLOWS_YAML"); wfPath != "" {
		wfs, err := harness.LoadWorkflows(wfPath)
		if err != nil {
			out.Error = err.Error()
		} else {
			client := of.NewClient("perf-ready")
			cs, err := harness.ApplyExpected(harness.Cases(wfs), os.Getenv("EXPECTED_JSON"))
			if err != nil {
				out.Error = err.Error()
			}
			for _, c := range cs {
				out.Correctness = append(out.Correctness, harness.Check(client, c))
			}
		}
	}

	if pr, err := probeConfig(); err != nil {
		out.ProbeError = err.Error()
	} else {
		out.Probe = pr
	}
	emit(out)
	// Exit without Shutdown: the measurement is complete.
	os.Exit(0)
}

func emit(o output) {
	_ = json.NewEncoder(os.Stdout).Encode(o)
}

// probeConfig repeats the SDK's config request once, with the same headers,
// and counts the bytes before and after gzip decoding.
func probeConfig() (*probe, error) {
	site := strings.TrimSpace(os.Getenv("DD_SITE"))
	if site == "" {
		site = "datadoghq.com"
	}
	u := url.URL{Scheme: "https", Host: "ufc-server.ff-cdn." + site, Path: "/api/v2/feature-flagging/config/rules-based/server"}
	if env := os.Getenv("DD_ENV"); env != "" {
		u.RawQuery = url.Values{"dd_env": {env}}.Encode()
	}
	req, err := http.NewRequest(http.MethodGet, u.String(), nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Accept-Encoding", "gzip")
	req.Header.Set("DD-Client-Library-Language", "go")
	req.Header.Set("DD-API-KEY", os.Getenv("DD_API_KEY"))

	var start, connStart, tcpDone, connDone, firstByte time.Time
	trace := &httptrace.ClientTrace{
		ConnectStart:         func(string, string) { connStart = time.Now() },
		ConnectDone:          func(string, string, error) { tcpDone = time.Now() },
		TLSHandshakeDone:     func(tls.ConnectionState, error) { connDone = time.Now() },
		GotFirstResponseByte: func() { firstByte = time.Now() },
	}
	req = req.WithContext(httptrace.WithClientTrace(req.Context(), trace))
	tr := &http.Transport{DisableCompression: true}
	client := &http.Client{Transport: tr, Timeout: 30 * time.Second}
	start = time.Now()
	resp, err := client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("probe request failed")
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(resp.Body)
	end := time.Now()
	if err != nil {
		return nil, fmt.Errorf("probe body read failed")
	}
	pr := &probe{
		Status:          resp.StatusCode,
		ContentEncoding: resp.Header.Get("Content-Encoding"),
		WireBytes:       int64(len(raw)),
		DecodedBytes:    int64(len(raw)),
		TTFBMs:          ms(firstByte.Sub(start)),
		TotalMs:         ms(end.Sub(start)),
	}
	if !connStart.IsZero() && !connDone.IsZero() {
		pr.ConnectMs = ms(connDone.Sub(connStart))
		pr.TCPConnectMs = ms(tcpDone.Sub(connStart))
	}
	if strings.EqualFold(pr.ContentEncoding, "gzip") {
		zr, err := gzip.NewReader(strings.NewReader(string(raw)))
		if err == nil {
			n, _ := io.Copy(io.Discard, zr)
			pr.DecodedBytes = n
		}
	}
	return pr, nil
}

// rss returns VmRSS from /proc/self/status in bytes.
func rss() int64 {
	b, err := os.ReadFile("/proc/self/status")
	if err != nil {
		return -1
	}
	for _, line := range strings.Split(string(b), "\n") {
		if strings.HasPrefix(line, "VmRSS:") {
			f := strings.Fields(line)
			if len(f) >= 2 {
				kb, _ := strconv.ParseInt(f[1], 10, 64)
				return kb * 1024
			}
		}
	}
	return -1
}
