<?php

// PHP-FPM endpoint. Each request does provider init and evaluates until it gets a real value,
// as an application that creates the provider in its front controller does.
// Workers do not share PHP state between requests. The sidecar delivers the configuration
// through shared memory, so a worker reads it without a network call of its own.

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
$attempts = 0;
$ready = false;
do {
    $attempts++;
    if (bench_details($client, $probe, $ctx)->getVariant() === $expected) {
        $ready = true;
        break;
    }
    usleep(1000);
} while (hrtime(true) - $t0 < $timeoutNs);
$t1 = hrtime(true);

$out = [
    'mode' => 'fpm',
    'pid' => getmypid(),
    'ready' => $ready,
    'ttr_ns' => $t1 - $t0,
    'attempts' => $attempts,
    'request_start_to_ready_ns' => (int) round((microtime(true) - $_SERVER['REQUEST_TIME_FLOAT']) * 1e9),
    'memory_after_load' => bench_memory(),
];
if (($_GET['checks'] ?? '') === '1') {
    $out['checks'] = [];
    foreach ($flags as $f) {
        $out['checks'][] = bench_check($client, $f, 'matching');
        $out['checks'][] = bench_check($client, $f, 'non_matching');
    }
}
header('Content-Type: application/json');
echo json_encode($out, JSON_UNESCAPED_SLASHES);
