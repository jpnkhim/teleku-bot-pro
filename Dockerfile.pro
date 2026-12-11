FROM python:3.11-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8000 PIP_NO_CACHE_DIR=1
COPY requirements-pro.txt .
RUN pip install --no-cache-dir -r requirements-pro.txt
COPY main_pro.py ./
COPY botaku/pro/ ./botaku/pro/
COPY webapp/ ./webapp/
RUN useradd --create-home --uid 10001 teleku && chown -R teleku:teleku /app
USER teleku
EXPOSE 8000
# SATU instance saja: scheduler + polling di proses ini, jangan scale >1.
CMD ["python", "-u", "main_pro.py"]
