# Gunakan base image Python
FROM python:3.11-slim

# Instalasi dependensi sistem yang dibutuhkan oleh OpenCV (digunakan DeepFace)
# PERBAIKAN: Menggunakan libgl1 yang lebih umum tersedia
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Set direktori kerja di dalam container
WORKDIR /app

# Salin file requirements dan install library Python
# Ini dilakukan terpisah agar Docker bisa menggunakan cache layer
COPY requirements.txt requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# Salin sisa kode aplikasi ke dalam container
COPY . .

# Perintah untuk menjalankan aplikasi menggunakan Gunicorn
# Gunicorn adalah server WSGI production-grade, jangan gunakan development server Flask
CMD ["gunicorn", "--bind", "0.0.0.0:8080", "--workers", "1", "--threads", "8", "--timeout", "0", "main:app"]