# Python server Flags SDK benchmark image: CPython 3.12 on Debian bookworm.
FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=0 PYTHONUNBUFFERED=1
WORKDIR /bench
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && python -c "import ddtrace, openfeature; print(ddtrace.__version__)"
COPY app/ /bench/app/
# Compile bytecode at build time so the first timed start does not pay for it.
RUN python -m compileall -q /usr/local/lib/python3.12/site-packages /bench/app
ENTRYPOINT ["python", "-u"]
