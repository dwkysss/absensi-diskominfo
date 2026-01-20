# Gunakan base image Python resmi
FROM python:3.11-slim

# Set working directory di dalam container
WORKDIR /app

# Salin file requirements terlebih dahulu untuk caching
COPY requirements.txt requirements.txt

# Install dependensi
RUN pip install --no-cache-dir -r requirements.txt

# Pre-download model DeepFace saat build untuk mempercepat startup
RUN python -c "from deepface import DeepFace; DeepFace.build_model('ArcFace')"

# Salin sisa kode aplikasi ke dalam container
COPY . .

# Perintah untuk menjalankan aplikasi menggunakan Gunicorn
# Gunicorn adalah server WSGI production-grade
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "8", "--timeout", "0", "main:app"]