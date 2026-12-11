# PHP 8.3 (CLI and PHP-FPM) on Debian bookworm with the ddtrace extension and the OpenFeature SDK.
FROM php:8.3-fpm-bookworm

ARG DD_TRACE_VERSION=2.0.0

RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates unzip libfcgi-bin procps \
 && rm -rf /var/lib/apt/lists/*

RUN curl -fsSLo /tmp/datadog-setup.php \
      "https://github.com/DataDog/dd-trace-php/releases/download/${DD_TRACE_VERSION}/datadog-setup.php" \
 && php /tmp/datadog-setup.php --php-bin=all --version="${DD_TRACE_VERSION}" \
 && rm /tmp/datadog-setup.php \
 && php -r 'exit(extension_loaded("ddtrace") ? 0 : 1);'

COPY --from=composer:2.8 /usr/bin/composer /usr/bin/composer

WORKDIR /bench
COPY composer.json /bench/
RUN composer install --no-dev --no-interaction --no-progress --optimize-autoloader

COPY app/ /bench/app/
COPY fpm/www.conf /usr/local/etc/php-fpm.d/www.conf
COPY fpm/zz-bench.ini /usr/local/etc/php/conf.d/zz-bench.ini
