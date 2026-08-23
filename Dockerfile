FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    OPENSSL_CONF=/etc/ssl/openssl.cnf

# Install runtime dependencies, CA certificates, and adjust SECLEVEL for OpenSSL 3 TLS compatibility
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && sed -i 's/DEFAULT@SECLEVEL=2/DEFAULT@SECLEVEL=1/g' /etc/ssl/openssl.cnf || true \
    && rm -rf /var/lib/apt/lists/*

# Install Python requirements
COPY requirements.txt .
RUN pip install --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Copy application source code
COPY . .

# Expose Koyeb HTTP port
EXPOSE 8000

# Run entry point
CMD ["python", "-u", "main.py"]
