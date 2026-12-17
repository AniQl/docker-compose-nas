FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    MPLCONFIGDIR=/tmp/matplotlib

RUN pip install --no-cache-dir \
        requests==2.32.3 \
        matplotlib==3.9.2 \
        tzdata

WORKDIR /app
COPY digest.py /app/digest.py
COPY healthcheck.py /app/healthcheck.py

CMD ["python", "digest.py", "--loop"]
