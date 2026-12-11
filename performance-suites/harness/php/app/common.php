<?php

declare(strict_types=1);

require __DIR__ . '/../vendor/autoload.php';

use DDTrace\OpenFeature\DataDogProvider;
use OpenFeature\OpenFeatureAPI;
use OpenFeature\implementation\flags\Attributes;
use OpenFeature\implementation\flags\MutableEvaluationContext;
use OpenFeature\interfaces\flags\Client;
use OpenFeature\interfaces\flags\EvaluationContext;

/** Reads the workflow list that run.py converts from workflows.yaml. */
function bench_workflows(): array
{
    $path = getenv('BENCH_WORKFLOWS') ?: '/inputs/workflows.json';
    return json_decode((string) file_get_contents($path), true, 512, JSON_THROW_ON_ERROR)['flags'];
}

/** Registers the Datadog provider and returns an OpenFeature client. This is the "provider init" step. */
function bench_client(): Client
{
    $api = OpenFeatureAPI::getInstance();
    $api->setProvider(new DataDogProvider());
    return $api->getClient('ffe-perf-php', '1.0');
}

function bench_context(array $ctx): EvaluationContext
{
    return new MutableEvaluationContext($ctx['targetingKey'], new Attributes($ctx['attributes'] ?? []));
}

/** Typed expected value of a variant, from the UFC string form in workflows.yaml. */
function bench_variant_value(array $flag, string $variant)
{
    $raw = $flag['variants'][$variant];
    return match ($flag['value_type']) {
        'BOOLEAN' => $raw === 'true',
        'INTEGER' => (int) $raw,
        'NUMERIC' => (float) $raw,
        'JSON' => json_decode($raw, true),
        default => $raw,
    };
}

/** A default value that no variant serves, so a default result is easy to see. */
function bench_default(array $flag)
{
    return match ($flag['value_type']) {
        'BOOLEAN' => !bench_variant_value($flag, $flag['contexts']['matching_variant']),
        'INTEGER' => -1,
        'NUMERIC' => -1.0,
        'JSON' => ['__default__' => true],
        default => '__default__',
    };
}

/**
 * Returns a closure that does one typical customer call: get<Type>Value.
 * The closure takes no arguments, so the timed loop has no extra work.
 */
function bench_call(Client $client, array $flag, EvaluationContext $ctx): \Closure
{
    $key = $flag['key'];
    $default = bench_default($flag);
    return match ($flag['value_type']) {
        'BOOLEAN' => fn () => $client->getBooleanValue($key, $default, $ctx),
        'INTEGER' => fn () => $client->getIntegerValue($key, $default, $ctx),
        'NUMERIC' => fn () => $client->getFloatValue($key, $default, $ctx),
        'JSON' => fn () => $client->getObjectValue($key, $default, $ctx),
        default => fn () => $client->getStringValue($key, $default, $ctx),
    };
}

/** Same as bench_call, but returns the details object (variant, reason, error). */
function bench_details(Client $client, array $flag, EvaluationContext $ctx)
{
    $key = $flag['key'];
    $default = bench_default($flag);
    return match ($flag['value_type']) {
        'BOOLEAN' => $client->getBooleanDetails($key, $default, $ctx),
        'INTEGER' => $client->getIntegerDetails($key, $default, $ctx),
        'NUMERIC' => $client->getFloatDetails($key, $default, $ctx),
        'JSON' => $client->getObjectDetails($key, $default, $ctx),
        default => $client->getStringDetails($key, $default, $ctx),
    };
}

/** Checks one context against its expected variant. Returns a result row. */
function bench_check(Client $client, array $flag, string $which): array
{
    $ctx = $flag['contexts'][$which];
    $expectedVariant = $flag['contexts'][$which . '_variant'];
    $details = bench_details($client, $flag, bench_context($ctx));
    $expectedValue = bench_variant_value($flag, $expectedVariant);
    $error = $details->getError();
    return [
        'flag' => $flag['key'],
        'context' => $which,
        'expected_variant' => $expectedVariant,
        'actual_variant' => $details->getVariant(),
        'expected_value' => $expectedValue,
        'actual_value' => $details->getValue(),
        'reason' => $details->getReason(),
        'error' => $error ? $error->getResolutionErrorCode()->getValue() : null,
        'ok' => $details->getVariant() === $expectedVariant && $details->getValue() === $expectedValue,
    ];
}

/** Memory of the whole container (PHP, sidecar) from cgroup v2, and of this process. */
function bench_memory(): array
{
    $status = (string) @file_get_contents('/proc/self/status');
    preg_match('/^VmRSS:\s+(\d+) kB/m', $status, $m);
    $cg = @file_get_contents('/sys/fs/cgroup/memory.current');
    return [
        'process_rss_bytes' => isset($m[1]) ? (int) $m[1] * 1024 : null,
        'php_heap_bytes' => memory_get_usage(true),
        'container_bytes' => $cg !== false ? (int) trim($cg) : null,
    ];
}
