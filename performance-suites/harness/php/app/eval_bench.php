<?php

// Per-call evaluation time with hrtime samples, through the OpenFeature client.
// Usage: php eval_bench.php <iterations> <warmup> <exposure:on|off>

declare(strict_types=1);

require __DIR__ . '/common.php';

[$iterations, $warmup, $exposure] = [(int) ($argv[1] ?? 100000), (int) ($argv[2] ?? 10000), $argv[3] ?? 'on'];
// The extension buffers at most 1000 exposures per request and drops the rest. A PHP-FPM request
// flushes its buffer at request end. To time the normal append path, and not the drop path,
// the loop flushes the buffer outside the timed calls every FLUSH_EVERY calls.
const FLUSH_EVERY = 500;
$flush = function_exists('DDTrace\\Testing\\flush_ffe_exposures') ? 'DDTrace\\Testing\\flush_ffe_exposures' : null;

/** p50/p99 of n timed calls after a short warmup. */
function bench_sample(\Closure $fn, int $n, ?string $flush): array
{
    for ($i = 0; $i < 2000; $i++) {
        $fn();
        if ($flush && $i % FLUSH_EVERY === 0) {
            $flush();
        }
    }
    $s = [];
    for ($i = 0; $i < $n; $i++) {
        $a = hrtime(true);
        $fn();
        $s[] = hrtime(true) - $a;
        if ($flush && $i % FLUSH_EVERY === FLUSH_EVERY - 1) {
            $flush();
        }
    }
    sort($s);
    return ['n' => $n, 'p50' => $s[intdiv($n, 2)], 'p90' => $s[(int) (0.9 * $n)], 'p99' => $s[(int) (0.99 * $n)]];
}

$flags = bench_workflows();
// Exposure-off runs load a doLog=false copy of the CDN payload through the offline source.
$offline = getenv('BENCH_OFFLINE_CONFIG');
if ($offline) {
    if (!\DDTrace\Testing\ffe_load_config((string) file_get_contents($offline))) {
        fwrite(STDERR, "ffe_load_config rejected {$offline}\n");
        exit(2);
    }
}
$client = bench_client();

// Wait until ready (the first evaluation waits for the CDN configuration).
$probe = $flags[0];
$deadline = hrtime(true) + 30_000_000_000;
while (bench_check($client, $probe, 'matching')['actual_variant'] === null && hrtime(true) < $deadline) {
    usleep(10000);
}

// Calibrate the cost of the timer and the closure call with an empty closure.
$noop = fn () => null;
$overhead = [];
for ($i = 0; $i < 100000; $i++) {
    $a = hrtime(true);
    $noop();
    $overhead[] = hrtime(true) - $a;
}
sort($overhead);

$results = [];
foreach ($flags as $flag) {
    $check = bench_check($client, $flag, 'matching');
    $checkNon = bench_check($client, $flag, 'non_matching');
    $row = ['flag' => $flag['key'], 'checks' => [$check, $checkNon]];
    if (!$check['ok']) {
        $results[] = $row + ['skipped' => 'matching context returned the wrong variant'];
        continue;
    }
    $call = bench_call($client, $flag, bench_context($flag['contexts']['matching']));
    for ($i = 0; $i < $warmup; $i++) {
        $call();
        if ($flush && $i % FLUSH_EVERY === 0) {
            $flush();
        }
    }
    gc_collect_cycles();
    $samples = new SplFixedArray($iterations);
    $loopStart = hrtime(true);
    for ($i = 0; $i < $iterations; $i++) {
        $a = hrtime(true);
        $call();
        $samples[$i] = hrtime(true) - $a;
        if ($flush && $i % FLUSH_EVERY === FLUSH_EVERY - 1) {
            $flush();
        }
    }
    $loopNs = hrtime(true) - $loopStart;
    $s = $samples->toArray();
    sort($s);
    $row['iterations'] = $iterations;
    $row['loop_ns'] = $loopNs;
    $row['samples_ns'] = [
        'min' => $s[0],
        'p50' => $s[(int) floor(0.50 * ($iterations - 1))],
        'p90' => $s[(int) floor(0.90 * ($iterations - 1))],
        'p99' => $s[(int) floor(0.99 * ($iterations - 1))],
        'p999' => $s[(int) floor(0.999 * ($iterations - 1))],
        'max' => $s[$iterations - 1],
        'mean' => array_sum($s) / $iterations,
    ];
    // Layer split for the same flag and context (detail only): the native engine call, and the
    // Datadog native Client without OpenFeature. Fewer samples; these are not the headline number.
    $ctxArr = $flag['contexts']['matching'];
    $type = ['BOOLEAN' => \DDTrace\FFE_BOOL, 'STRING' => \DDTrace\FFE_STRING, 'INTEGER' => \DDTrace\FFE_INT,
             'NUMERIC' => \DDTrace\FFE_FLOAT, 'JSON' => \DDTrace\FFE_OBJECT][$flag['value_type']];
    $native = fn () => \DDTrace\ffe_evaluate($flag['key'], $type, $ctxArr['targetingKey'], $ctxArr['attributes'], false);
    $ddClient = new \DDTrace\FeatureFlags\Client();
    $ddCtx = ['targetingKey' => $ctxArr['targetingKey']] + $ctxArr['attributes'];
    $default = bench_default($flag);
    $ddCall = match ($flag['value_type']) {
        'BOOLEAN' => fn () => $ddClient->getBooleanValue($flag['key'], $default, $ddCtx),
        default => fn () => $ddClient->getStringValue($flag['key'], $default, $ddCtx),
    };
    $row['layers_ns'] = ['native_ffe_evaluate' => bench_sample($native, 20000, $flush),
                         'datadog_client' => bench_sample($ddCall, 20000, $flush)];
    $results[] = $row;
}

echo json_encode([
    'mode' => 'eval',
    'exposure' => $exposure,
    'exposure_flush' => $flush !== null ? 'every ' . FLUSH_EVERY . ' calls, outside the timed calls' : 'unavailable',
    'timer_overhead_ns' => ['p50' => $overhead[50000], 'p99' => $overhead[99000]],
    'memory_after_load' => bench_memory(),
    'results' => $results,
], JSON_UNESCAPED_SLASHES) . "\n";
