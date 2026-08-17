FROM python:3.12-slim

WORKDIR /app

# Certificati aggiuntivi opzionali. Servono solo dove un antivirus o un proxy
# aziendale ispeziona il traffico TLS e ri-firma i certificati con una propria
# root CA: l'host la riconosce, il container no. La cartella e' gitignorata,
# quindi la build resta identica su una macchina senza intercettazione.
COPY cert[s] /usr/local/share/ca-certificates/extra/
RUN if [ -n "$(ls -A /usr/local/share/ca-certificates/extra 2>/dev/null)" ]; then \
        apt-get update && apt-get install -y --no-install-recommends ca-certificates && \
        update-ca-certificates && \
        rm -rf /var/lib/apt/lists/*; \
    fi
ENV REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8001

CMD ["sh", "-c", "alembic upgrade head && python -m db.seed && uvicorn main:app --host 0.0.0.0 --port 8001"]
