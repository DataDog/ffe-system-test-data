<?php

// Time to ready in one PHP CLI process: provider init until the first evaluation with a real value.
// The first evaluation of a process waits for the sidecar to deliver the CDN configuration.

declare(strict_types=1);

require __DIR__ . '/common.php';

$flags = bench_workflows();
$probe = null;
foreach ($flags as $f) {
    if ($f['key'] === 'bench-wf-beta-allowlist') {
        $probe = $f;
    }
}
$ctx = bench_context($probe['contexts']['matching']);
$expected = $probe['contexts']['matching_variant'];
$timeoutNs = (int) (getenv('BENCH_TTR_TIMEOUT_MS') ?: 30000) * 1000000;

$t0 = hrtime(true);
$client = bench_client();
$tProvider = hrtime(true);

$attempts = 0;
$firstEvalNs = null;
$ready = false;
do {
    $attempts++;
    $d = bench_details($client, $probe, $ctx);
    if ($firstEvalNs === null) {
        $firstEvalNs = hrtime(true) - $tProvider;
    }
    if ($d->getVariant() === $expected) {
        $ready = true;
        break;
    }
    usleep(1000);
} while (hrtime(true) - $t0 < $timeoutNs);
$t1 = hrtime(true);
$wallReady = microtime(true);

$checks = [];
foreach ($flags as $f) {
    $checks[] = bench_check($client, $f, 'matching');
    $checks[] = bench_check($client, $f, 'non_matching');
}

echo json_encode([
    'mode' => 'cli',
    'ready' => $ready,
    'ttr_ns' => $t1 - $t0,
    'provider_init_ns' => $tProvider - $t0,
    'first_eval_ns' => $firstEvalNs,
    'attempts' => $attempts,
    // From PHP request start (before autoload and provider init) to ready. Coarse wall clock.
    'request_start_to_ready_ns' => (int) round(($wallReady - $_SERVER['REQUEST_TIME_FLOAT']) * 1e9),
    'memory_after_load' => bench_memory(),
    'provider_state' => function_exists('DDTrace\\Internal\\ffe_provider_state') ? \DDTrace\Internal\ffe_provider_state() : null,
    'checks' => $checks,
], JSON_UNESCAPED_SLASHES) . "\n";
