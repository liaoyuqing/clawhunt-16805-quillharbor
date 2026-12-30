# Quillharbor target service image (first build needs network for pip).
FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=UTC
WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt
COPY quill /app/quill
EXPOSE 8080
CMD ["python", "-m", "quill"]
