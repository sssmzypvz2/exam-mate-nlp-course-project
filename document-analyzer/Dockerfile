FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr tesseract-ocr-chi-sim tesseract-ocr-eng \
    libreoffice-impress fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml constraints-tested.txt ./
COPY app ./app
RUN pip install --no-cache-dir -c constraints-tested.txt .
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
