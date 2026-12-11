// Package harness holds the shared code of the Go FFE performance harness:
// the workflow inputs from workflows.yaml and the provider setup.
package harness

import (
	"context"
	"encoding/json"
	"fmt"
	"os"

	of "github.com/open-feature/go-sdk/openfeature"
	"gopkg.in/yaml.v3"
)

// Context is one evaluation context from workflows.yaml.
type Context struct {
	TargetingKey string         `yaml:"targetingKey"`
	Attributes   map[string]any `yaml:"attributes"`
}

// EvalContext returns the OpenFeature evaluation context.
func (c Context) EvalContext() of.EvaluationContext {
	attrs := make(map[string]any, len(c.Attributes))
	for k, v := range c.Attributes {
		attrs[k] = v
	}
	return of.NewEvaluationContext(c.TargetingKey, attrs)
}

// Workflow is one workflow flag and its contexts.
type Workflow struct {
	Key       string `yaml:"key"`
	ValueType string `yaml:"value_type"`
	Contexts  struct {
		Matching           Context `yaml:"matching"`
		MatchingVariant    string  `yaml:"matching_variant"`
		NonMatching        Context `yaml:"non_matching"`
		NonMatchingVariant string  `yaml:"non_matching_variant"`
	} `yaml:"contexts"`
}

// Case is one (workflow, context) pair with the expected variant.
type Case struct {
	Workflow        Workflow
	ContextName     string // "matching" or "non_matching"
	Context         Context
	ExpectedVariant string
}

// Name returns "<flag key>/<context name>".
func (c Case) Name() string { return c.Workflow.Key + "/" + c.ContextName }

// LoadWorkflows reads workflows.yaml.
func LoadWorkflows(path string) ([]Workflow, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var doc struct {
		Flags []Workflow `yaml:"flags"`
	}
	if err := yaml.Unmarshal(b, &doc); err != nil {
		return nil, fmt.Errorf("parse %s: %w", path, err)
	}
	if len(doc.Flags) == 0 {
		return nil, fmt.Errorf("%s has no flags", path)
	}
	return doc.Flags, nil
}

// Cases returns the matching and non-matching case of every workflow.
func Cases(wfs []Workflow) []Case {
	var out []Case
	for _, w := range wfs {
		out = append(out,
			Case{w, "matching", w.Contexts.Matching, w.Contexts.MatchingVariant},
			Case{w, "non_matching", w.Contexts.NonMatching, w.Contexts.NonMatchingVariant},
		)
	}
	return out
}

// Evaluator evaluates one case through the OpenFeature client, the way an
// application calls it. It returns nothing so that the hot loop has no
// extra work.
type Evaluator func()

// NewEvaluator builds the call for a case. The context is built once.
func NewEvaluator(client *of.Client, c Case) Evaluator {
	ctx := context.Background()
	ec := c.Context.EvalContext()
	key := c.Workflow.Key
	switch c.Workflow.ValueType {
	case "BOOLEAN":
		return func() { _, _ = client.BooleanValue(ctx, key, false, ec) }
	default:
		return func() { _, _ = client.StringValue(ctx, key, "harness-default", ec) }
	}
}

// Result is the outcome of one correctness check.
type Result struct {
	Case     string `json:"case"`
	Expected string `json:"expected_variant"`
	Variant  string `json:"variant"`
	Value    any    `json:"value"`
	Reason   string `json:"reason"`
	Error    string `json:"error,omitempty"`
	OK       bool   `json:"ok"`
}

// Check evaluates a case with details and compares the variant.
func Check(client *of.Client, c Case) Result {
	ctx := context.Background()
	ec := c.Context.EvalContext()
	r := Result{Case: c.Name(), Expected: c.ExpectedVariant}
	var (
		variant, reason string
		value           any
		err             error
	)
	switch c.Workflow.ValueType {
	case "BOOLEAN":
		d, e := client.BooleanValueDetails(ctx, c.Workflow.Key, false, ec)
		variant, reason, value, err = d.Variant, string(d.Reason), d.Value, e
	default:
		d, e := client.StringValueDetails(ctx, c.Workflow.Key, "harness-default", ec)
		variant, reason, value, err = d.Variant, string(d.Reason), d.Value, e
	}
	r.Variant, r.Reason, r.Value = variant, reason, value
	if err != nil {
		r.Error = err.Error()
	}
	r.OK = err == nil && variant == c.ExpectedVariant
	return r
}

// ApplyExpected replaces the expected variants with the ones in the JSON file
// at path (from prepare_local.py). An empty path keeps workflows.yaml.
func ApplyExpected(cs []Case, path string) ([]Case, error) {
	if path == "" {
		return cs, nil
	}
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var m map[string]struct {
		Variant string `json:"variant"`
	}
	if err := json.Unmarshal(b, &m); err != nil {
		return nil, fmt.Errorf("parse %s: %w", path, err)
	}
	for i := range cs {
		if e, ok := m[cs[i].Name()]; ok {
			cs[i].ExpectedVariant = e.Variant
		}
	}
	return cs, nil
}
