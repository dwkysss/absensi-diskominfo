from geopy.distance import geodesic
from flask import Flask, render_template, request, jsonify, redirect, url_for, flash, session
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import generate_password_hash, check_password_hash
import os
import base64
import numpy as np
from deepface import DeepFace
from scipy.spatial.distance import cosine
from datetime import datetime
from functools import wraps
from datetime import date, timedelta
from calendar import monthrange
from sqlalchemy import func
from datetime import time
from werkzeug.utils import secure_filename
import google.cloud.error_reporting
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment
from flask import send_file
import io
from geopy.geocoders import Nominatim

# --- INISIALISASI & KONFIGURASI ---
app = Flask(__name__, template_folder='app/templates', static_folder='app/static')

# --- PERBAIKAN UNTUK DEPLOYMENT ---
# Logika untuk menentukan koneksi database berdasarkan lingkungan (Cloud Run vs Lokal).

# Cek apakah aplikasi berjalan di lingkungan Google Cloud
if os.environ.get('CLOUD_SQL_CONNECTION_NAME'):
    # Gunakan Unix Socket untuk koneksi aman di Cloud Run
    db_user = os.environ.get('DB_USER')
    db_pass = os.environ.get('DB_PASS')
    db_name = os.environ.get('DB_NAME')
    db_conn_name = os.environ.get('CLOUD_SQL_CONNECTION_NAME')
    
    app.config['SQLALCHEMY_DATABASE_URI'] = (
        f"mysql+pymysql://{db_user}:{db_pass}@/{db_name}"
        f"?unix_socket=/cloudsql/{db_conn_name}"
    )
else:
    # Gunakan koneksi TCP untuk development (membaca env var juga)
    db_user = os.environ.get('DB_USER', 'root')
    db_pass = os.environ.get('DB_PASS', '') # Default password kosong
    db_name = os.environ.get('DB_NAME', 'db_absensi')
    # PERBAIKAN: Gunakan alamat khusus Docker untuk Windows/Mac agar bisa terhubung ke proxy
    db_host = os.environ.get('DB_HOST', 'host.docker.internal') 
    
    app.config['SQLALCHEMY_DATABASE_URI'] = (
        f"mysql+pymysql://{db_user}:{db_pass}@{db_host}:3306/{db_name}"
    )

# Atur Secret Key dari environment variable untuk keamanan.
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'kunci-rahasia-lokal-untuk-development')
# --- AKHIR PERBAIKAN ---

app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# --- CATATAN PENTING UNTUK DEPLOYMENT ---
# Kode di bawah ini untuk menyimpan file di folder lokal.
# Ini TIDAK AKAN BEKERJA dengan benar di Cloud Run karena file akan hilang.
# Untuk produksi, logika ini perlu diganti untuk mengunggah file ke Google Cloud Storage.
app.config['UPLOAD_FOLDER'] = os.path.join(app.root_path, 'app/static/uploads')
if not os.path.exists(app.config['UPLOAD_FOLDER']):
    os.makedirs(app.config['UPLOAD_FOLDER'])
PROFILE_PICS_FOLDER = os.path.join(app.root_path, 'app/static/uploads/profile_pics')
app.config['PROFILE_PICS_FOLDER'] = PROFILE_PICS_FOLDER
if not os.path.exists(PROFILE_PICS_FOLDER):
    os.makedirs(PROFILE_PICS_FOLDER)

db = SQLAlchemy(app)
# Inisialisasi Google Cloud Error Reporting
try:
    error_reporting_client = google.cloud.error_reporting.Client()
except google.auth.exceptions.DefaultCredentialsError:
    pass # Abaikan jika tidak ada kredensial (misalnya saat berjalan di lokal)

# --- MODEL DATABASE (ORM) ---
class User(db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    nama = db.Column(db.String(255), nullable=False)
    nip = db.Column(db.String(50), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    jabatan = db.Column(db.String(100))
    role = db.Column(db.String(20), nullable=False, default='user')
    face_embedding = db.Column(db.Text)
    attendances = db.relationship('AttendanceRecord', backref='user', lazy=True)
    email = db.Column(db.String(120))
    foto_profil = db.Column(db.String(255), default='default.jpg') # Nama file foto default
    status_kepegawaian = db.Column(db.String(50), nullable=False, default='Aktif')

class AttendanceRecord(db.Model):
    __tablename__ = 'attendance_records'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    tipe_absen = db.Column(db.String(50), nullable=False)
    timestamp = db.Column(db.DateTime, nullable=False)
    latitude = db.Column(db.Float)
    longitude = db.Column(db.Float)
    foto_absen = db.Column(db.String(255))
    skor_kemiripan = db.Column(db.Float)
    keterangan = db.Column(db.Text)

class Setting(db.Model):
    __tablename__ = 'settings'
    id = db.Column(db.Integer, primary_key=True)
    setting_key = db.Column(db.String(100), unique=True, nullable=False)
    setting_value = db.Column(db.String(255), nullable=False)

class Category(db.Model):
    __tablename__ = 'categories'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    photos = db.relationship('EventPhoto', backref='category', lazy=True)

class EventPhoto(db.Model):
    __tablename__ = 'event_photos'
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    caption = db.Column(db.Text)
    category_id = db.Column(db.Integer, db.ForeignKey('categories.id'))
    uploader_user_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    recognized_users = db.relationship('User', secondary='photo_recognitions', backref='photos_in')

class PhotoRecognition(db.Model):
    __tablename__ = 'photo_recognitions'
    id = db.Column(db.Integer, primary_key=True)
    photo_id = db.Column(db.Integer, db.ForeignKey('event_photos.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)

# --- DECORATORS (PELINDUNG RUTE) ---

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            # Cek apakah ini adalah permintaan API (mengharapkan JSON)
            if request.headers.get('Content-Type') == 'application/json':
                return jsonify({'success': False, 'message': 'Sesi berakhir, silakan login kembali.'}), 401
            
            # Jika bukan permintaan API, redirect ke halaman login
            flash('Anda harus login untuk mengakses halaman ini.', 'warning')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'role' not in session or session.get('role') != 'admin':
            flash('Akses ditolak. Halaman ini khusus untuk admin.', 'danger')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

@app.context_processor
def inject_logo():
    logo_setting = Setting.query.filter_by(setting_key='app_logo').first()
    logo_filename = logo_setting.setting_value if logo_setting else 'default_logo.png'
    return dict(app_logo=logo_filename)

# Inisialisasi Geolocator (cukup sekali)
geolocator = Nominatim(user_agent="absensi_app")

def get_address_from_coords(lat, lon):
    """Mengubah koordinat menjadi alamat yang bisa dibaca."""
    if lat is None or lon is None:
        return "Lokasi tidak tercatat"
    try:
        location = geolocator.reverse((lat, lon), exactly_one=True, timeout=10)
        return location.address if location else "Alamat tidak ditemukan"
    except Exception:
        return "Gagal mengambil nama lokasi"
    
# --- FUNGSI BANTU BARU UNTUK DETEKSI WAJAH ---
def recognize_faces_in_photo(photo_path):
    """
    Mendeteksi dan mengenali wajah di dalam sebuah foto,
    membandingkannya dengan database wajah, dan menerapkan threshold yang ketat.
    Mengembalikan sebuah set berisi NIP pengguna yang berhasil dikenali.
    """
    try:
        # Threshold untuk cosine distance dengan model ArcFace. 
        # Nilai yang lebih rendah berarti lebih ketat/mirip.
        threshold = 0.5
        
        # DeepFace.find mengembalikan list of DataFrames, satu untuk setiap wajah yang terdeteksi
        dfs_list = DeepFace.find(
            img_path=photo_path,
            db_path="face_db",
            model_name='ArcFace',
            distance_metric='cosine',
            enforce_detection=False
        )
        
        recognized_user_nips = set()
        for df in dfs_list:
            if not df.empty:
                # Ambil hasil terbaik (baris pertama) untuk wajah yang terdeteksi saat ini
                best_match = df.iloc[0]
                distance = best_match['distance']
                
                # HANYA terima hasil jika jaraknya di bawah threshold
                if distance < threshold:
                    identity_path = best_match['identity']
                    # Ekstrak NIP dari path, contoh: 'face_db/12345_Budi_Santoso/face_1.jpg' -> '12345'
                    nip = os.path.basename(os.path.dirname(identity_path)).split('_')[0]
                    recognized_user_nips.add(nip)
        
        return recognized_user_nips
        
    except Exception as e:
        print(f"Error saat proses deteksi wajah: {e}")
        return set() # Kembalikan set kosong jika terjadi error

# --- RUTE UTAMA & AUTENTIKASI ---
@app.route('/')
def index():
    return redirect(url_for('login'))

@app.route('/login', methods=['GET', 'POST'])
def login():
    # Jika user sudah login, langsung arahkan ke dashboard
    if 'user_id' in session:
        return redirect(url_for('dashboard'))

    # Hanya proses form jika metodenya POST
    if request.method == 'POST':
        nip = request.form.get('nip')
        password = request.form.get('password')
        
        # Pastikan NIP dan Password diisi
        if not nip or not password:
            flash('NIP dan Password harus diisi.', 'warning')
            return redirect(url_for('login'))

        # Cari user berdasarkan NIP
        user = User.query.filter_by(nip=nip).first()

        # Cek apakah user ada DAN passwordnya cocok
        if user and check_password_hash(user.password_hash, password):
            session['user_id'] = user.id
            session['nama'] = user.nama
            session['role'] = user.role
            flash('Login berhasil!', 'success')
            
            # Jika user belum setup wajah, arahkan ke sana
            if not user.face_embedding:
                return redirect(url_for('setup_wajah'))

            # Arahkan sesuai peran
            if user.role == 'admin':
                return redirect(url_for('admin_dashboard'))
            else:
                return redirect(url_for('dashboard'))
        else:
            flash('Login gagal. Periksa kembali NIP dan password Anda.', 'danger')
            return redirect(url_for('login'))

    # Jika metodenya GET, tampilkan halaman login
    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        nama = request.form['nama']
        nip = request.form['nip']
        password = request.form['password']
        jabatan = request.form.get('jabatan')

        if User.query.filter_by(nip=nip).first():
            flash('NIP sudah terdaftar.', 'danger')
            return redirect(url_for('register'))

        hashed_password = generate_password_hash(password)

        # Buat user baru tanpa face_embedding
        new_user = User(
            nama=nama, nip=nip, password_hash=hashed_password,
            jabatan=jabatan, role='user'
        )
        db.session.add(new_user)
        db.session.commit()

        flash('Registrasi berhasil! Silakan login untuk melengkapi data wajah Anda.', 'success')
        return redirect(url_for('login'))

    return render_template('register.html')

@app.route('/logout')
@login_required
def logout():
    session.clear()
    flash('Anda telah logout.', 'info')
    return redirect(url_for('login'))

# --- RUTE AREA PENGGUNA ---
# ... (sisa kode Anda tetap sama dari sini ke bawah) ...

@app.route('/dashboard')
@login_required
def dashboard():
    # Jika yang login adalah admin, arahkan ke dashboard admin
    if session.get('role') == 'admin':
        return redirect(url_for('admin_dashboard'))

    # Jika user biasa, siapkan data untuk dashboard personal
    user_id = session['user_id']
    user = User.query.get(user_id)
    
    # --- 1. Data untuk Ringkasan Hari Ini ---
    today = datetime.now().date()
    start_of_day = datetime.combine(today, datetime.min.time())
    end_of_day = datetime.combine(today, datetime.max.time())

    # Cari absen masuk dan pulang hari ini
    absen_masuk_hari_ini = AttendanceRecord.query.filter(
        AttendanceRecord.user_id == user_id,
        AttendanceRecord.tipe_absen == 'masuk',
        AttendanceRecord.timestamp.between(start_of_day, end_of_day)
    ).first()

    absen_pulang_hari_ini = AttendanceRecord.query.filter(
        AttendanceRecord.user_id == user_id,
        AttendanceRecord.tipe_absen == 'pulang',
        AttendanceRecord.timestamp.between(start_of_day, end_of_day)
    ).first()

    # Hitung durasi kerja
    durasi_kerja = None
    if absen_masuk_hari_ini and absen_pulang_hari_ini:
        durasi = absen_pulang_hari_ini.timestamp - absen_masuk_hari_ini.timestamp
        # Format durasi menjadi jam dan menit
        total_seconds = int(durasi.total_seconds())
        hours, remainder = divmod(total_seconds, 3600)
        minutes, _ = divmod(remainder, 60)
        durasi_kerja = f"{hours} jam {minutes} menit"

    # Tentukan status hari ini
    status_hari_ini = "Belum Absen"
    if absen_masuk_hari_ini:
        status_hari_ini = "Sudah Absen Masuk"
    if absen_pulang_hari_ini:
        status_hari_ini = "Selesai Bekerja"
        
    ringkasan = {
        'status': status_hari_ini,
        'jam_masuk': absen_masuk_hari_ini.timestamp if absen_masuk_hari_ini else None,
        'jam_pulang': absen_pulang_hari_ini.timestamp if absen_pulang_hari_ini else None,
        'durasi': durasi_kerja
    }

    # --- 2. Data untuk Riwayat Absen Terbaru ---
    riwayat_terbaru = AttendanceRecord.query.filter_by(user_id=user_id).order_by(AttendanceRecord.timestamp.desc()).limit(5).all()

    return render_template('dashboard.html', user=user, ringkasan=ringkasan, riwayat=riwayat_terbaru, now=datetime.now())

@app.route('/kehadiran')
@login_required
def kehadiran():
    user = User.query.get(session['user_id'])

    # Cek status absen hari ini untuk membuat tombol lebih pintar
    today = datetime.now().date()
    start_of_day = datetime.combine(today, datetime.min.time())
    end_of_day = datetime.combine(today, datetime.max.time())

    absen_masuk_hari_ini = AttendanceRecord.query.filter(
        AttendanceRecord.user_id == user.id,
        AttendanceRecord.tipe_absen == 'masuk',
        AttendanceRecord.timestamp.between(start_of_day, end_of_day)
    ).first()

    absen_pulang_hari_ini = AttendanceRecord.query.filter(
        AttendanceRecord.user_id == user.id,
        AttendanceRecord.tipe_absen == 'pulang',
        AttendanceRecord.timestamp.between(start_of_day, end_of_day)
    ).first()

    return render_template('kehadiran.html', user=user, absen_masuk=absen_masuk_hari_ini, absen_pulang=absen_pulang_hari_ini)

@app.route('/riwayat')
@login_required
def riwayat():
    user_id = session['user_id']
    user = User.query.get(user_id)
    records = AttendanceRecord.query.filter_by(user_id=user_id).order_by(AttendanceRecord.timestamp.desc()).all()
    return render_template('riwayat.html', user=user, records=records)

@app.route('/profil')
@login_required
def profil():
    user = User.query.get(session['user_id'])

    # --- Logika untuk Statistik Bulan Ini ---
    today = date.today()
    start_of_month = today.replace(day=1)
    _, last_day_of_month = monthrange(today.year, today.month)
    end_of_month = today.replace(day=last_day_of_month)

    # Hitung hari kerja sejauh ini di bulan ini
    hari_kerja_sejauh_ini = 0
    d = start_of_month
    while d <= today:
        if d.weekday() < 5: # Senin-Jumat
            hari_kerja_sejauh_ini += 1
        d += timedelta(days=1)

    # Hitung jumlah hari hadir
    jumlah_hadir = db.session.query(func.count(func.distinct(func.date(AttendanceRecord.timestamp)))).filter(
            AttendanceRecord.user_id == user.id,
            func.date(AttendanceRecord.timestamp).between(start_of_month, end_of_month)
        ).scalar()
    
    persentase_kehadiran = (jumlah_hadir / hari_kerja_sejauh_ini * 100) if hari_kerja_sejauh_ini > 0 else 0
    
    statistik = {
        'hadir': jumlah_hadir,
        'persentase': round(persentase_kehadiran, 2)
    }

    # --- Logika untuk Riwayat Absen Singkat ---
    riwayat_terbaru = AttendanceRecord.query.filter_by(user_id=user.id).order_by(AttendanceRecord.timestamp.desc()).limit(5).all()

    return render_template('profil.html', user=user, statistik=statistik, riwayat=riwayat_terbaru)


@app.route('/setup_wajah', methods=['GET', 'POST'])
@login_required
def setup_wajah():
    user = User.query.get(session['user_id'])
    if request.method == 'POST':
        photos = request.files.getlist('photos')
        if not photos or photos[0].filename == '':
            flash('Anda harus memilih minimal satu foto.', 'warning')
            return redirect(url_for('setup_wajah'))

        # Buat path folder khusus untuk pengguna ini di dalam face_db
        user_folder_name = f"{user.nip}_{user.nama.replace(' ', '_')}"
        user_face_db_path = os.path.join('face_db', user_folder_name)
        os.makedirs(user_face_db_path, exist_ok=True)

        try:
            list_embeddings = []
            
            for i, photo in enumerate(photos):
                # Buat nama file yang unik untuk disimpan
                filename = f"face_{i+1}.jpg"
                save_path = os.path.join(user_face_db_path, filename)

                # Simpan salinan file foto ke folder face_db
                photo.seek(0) # Pindahkan cursor ke awal file
                photo.save(save_path)
                
                # Buat embedding dari file yang baru disimpan
                embedding_obj = DeepFace.represent(
                    img_path=save_path, 
                    model_name='ArcFace', 
                    enforce_detection=True
                )[0]['embedding']
                list_embeddings.append(embedding_obj)

            if not list_embeddings:
                raise ValueError('Tidak ada wajah yang bisa dideteksi dari foto yang diunggah.')
            
            # Hitung rata-rata embedding dan simpan ke database user
            master_embedding = np.mean(list_embeddings, axis=0)
            user.face_embedding = str(master_embedding.tolist())
            db.session.commit()

            flash('Data wajah berhasil disimpan! Anda sekarang bisa melakukan absensi.', 'success')
            return redirect(url_for('dashboard'))

        except Exception as e:
            flash(f'Gagal memproses foto wajah: {e}', 'danger')
            # Jika gagal, hapus folder yang mungkin sudah dibuat
            if os.path.exists(user_face_db_path):
                import shutil
                shutil.rmtree(user_face_db_path)
            return redirect(url_for('setup_wajah'))

    return render_template('setup_wajah.html')


@app.route('/ganti_password', methods=['GET', 'POST'])
@login_required
def ganti_password():
    if request.method == 'POST':
        password_lama = request.form.get('password_lama')
        password_baru = request.form.get('password_baru')
        konfirmasi_password = request.form.get('konfirmasi_password')

        user = User.query.get(session['user_id'])

        # Validasi 1: Cek password lama
        if not check_password_hash(user.password_hash, password_lama):
            flash('Password lama salah.', 'danger')
            return redirect(url_for('ganti_password'))

        # Validasi 2: Cek password baru tidak kosong dan cocok dengan konfirmasi
        if not password_baru or password_baru != konfirmasi_password:
            flash('Password baru tidak cocok atau kosong.', 'danger')
            return redirect(url_for('ganti_password'))

        # Update password
        user.password_hash = generate_password_hash(password_baru)
        db.session.commit()

        flash('Password berhasil diperbarui.', 'success')
        return redirect(url_for('profil'))

    return render_template('ganti_password.html')

@app.route('/edit_profil', methods=['GET', 'POST'])
@login_required
def edit_profil():
    user = User.query.get(session['user_id'])
    if request.method == 'POST':
        # Update data teks
        user.nama = request.form.get('nama')
        user.email = request.form.get('email')
        user.jabatan = request.form.get('jabatan')

        # Proses upload foto profil jika ada
        if 'foto_profil' in request.files:
            file = request.files['foto_profil']
            if file.filename != '':
                # Buat nama file yang aman
                filename = secure_filename(f"user_{user.id}.jpg")
                file.save(os.path.join(app.config['PROFILE_PICS_FOLDER'], filename))
                user.foto_profil = filename

        db.session.commit()
        flash('Profil berhasil diperbarui.', 'success')
        return redirect(url_for('profil'))

    return render_template('edit_profil.html', user=user)


# --- RUTE AREA PENGGUNA (TAMBAHAN & PERUBAHAN) ---

# PERBARUI FUNGSI GALLERY INI
@app.route('/gallery', methods=['GET', 'POST'])
@login_required
def gallery():
    user_id = session['user_id']
    
    # --- Logika untuk Unggah Foto (POST) ---
    if request.method == 'POST':
        photo_file = request.files.get('photo')
        caption = request.form.get('caption')
        category_id = request.form.get('category_id')
        if category_id == '':
            category_id = None

        if photo_file and photo_file.filename != '':
            # Simpan file (ganti dengan logika GCS saat deploy)
            filename = secure_filename(photo_file.filename)
            photo_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            photo_file.save(photo_path)

            new_photo = EventPhoto(
                filename=filename,
                caption=caption,
                category_id=category_id,
                uploader_user_id=user_id
            )
            db.session.add(new_photo)
            db.session.commit()

            # Jalankan deteksi wajah di latar belakang jika memungkinkan,
            # untuk sekarang kita jalankan langsung.
            try:
                dfs_list = DeepFace.find(
                    img_path=photo_path,
                    db_path="face_db",
                    model_name='ArcFace',
                    enforce_detection=False
                )
                
                recognized_nips = recognize_faces_in_photo(photo_path)
        
                if recognized_nips:
                    for nip in recognized_nips:
                        user = User.query.filter_by(nip=nip).first()
                        if user:
                            recognition = PhotoRecognition(photo_id=new_photo.id, user_id=user.id)
                            db.session.add(recognition)
                    db.session.commit()
                
                flash(f'Foto berhasil diunggah dan {len(recognized_nips)} wajah terdeteksi (dengan verifikasi).', 'success')
            except Exception as e:
                flash(f'Foto diunggah, tapi gagal melakukan deteksi wajah: {e}', 'warning')
            
            return redirect(url_for('gallery'))

    # --- Logika untuk Menampilkan Galeri (GET) ---
    categories = Category.query.all()
    filter_by = request.args.get('filter', 'all')
    
    query = EventPhoto.query
    
    if filter_by == 'mine':
        query = query.join(PhotoRecognition).filter(PhotoRecognition.user_id == user_id)
    elif filter_by.isdigit():
        query = query.filter(EventPhoto.category_id == int(filter_by))

    photos = query.order_by(EventPhoto.created_at.desc()).all()
    
    return render_template('gallery.html', photos=photos, categories=categories, current_filter=filter_by)

# TAMBAHKAN DUA RUTE BARU INI
@app.route('/gallery/edit/<int:photo_id>', methods=['GET', 'POST'])
@login_required
def edit_gallery_photo(photo_id):
    photo = EventPhoto.query.get_or_404(photo_id)
    # Otorisasi: Pastikan hanya pengunggah foto yang bisa mengedit
    if photo.uploader_user_id != session['user_id']:
        flash('Anda tidak memiliki izin untuk mengedit foto ini.', 'danger')
        return redirect(url_for('gallery'))
    
    categories = Category.query.all()
    if request.method == 'POST':
        photo.caption = request.form.get('caption')
        photo.category_id = request.form.get('category_id') if request.form.get('category_id') else None
        db.session.commit()
        flash('Data foto berhasil diperbarui.', 'success')
        return redirect(url_for('gallery'))
        
    return render_template('edit_gallery_photo.html', photo=photo, categories=categories)


@app.route('/gallery/delete/<int:photo_id>', methods=['POST'])
@login_required
def delete_gallery_photo(photo_id):
    photo = EventPhoto.query.get_or_404(photo_id)
    # Otorisasi: Pastikan hanya pengunggah foto yang bisa menghapus
    if photo.uploader_user_id != session['user_id']:
        flash('Anda tidak memiliki izin untuk menghapus foto ini.', 'danger')
        return redirect(url_for('gallery'))

    try:
        os.remove(os.path.join(app.config['UPLOAD_FOLDER'], photo.filename))
    except OSError as e:
        flash(f'Gagal menghapus file fisik: {e}', 'warning')
    
    db.session.delete(photo)
    db.session.commit()
    flash('Foto kegiatan berhasil dihapus.', 'success')
    return redirect(url_for('gallery'))

# --- RUTE AREA ADMIN ---
@app.route('/admin/dashboard')
@admin_required
def admin_dashboard():
    today = datetime.now().date()
    start_of_day = datetime.combine(today, datetime.min.time())
    end_of_day = datetime.combine(today, datetime.max.time())

    # --- 1. Logika Statistik Baru dengan Info Terlambat ---
    total_pegawai = User.query.filter_by(role='user').count()
    
    # Ambil pengaturan batas terlambat dari database
    try:
        batas_terlambat_str = Setting.query.filter_by(setting_key='batas_waktu_terlambat').first().setting_value
        batas_terlambat = time.fromisoformat(batas_terlambat_str)
    except:
        batas_terlambat = time.fromisoformat("08:30") # Gunakan default jika setting tidak ada

    # Ambil semua data absen masuk hari ini untuk pegawai biasa
    records_masuk_hari_ini = AttendanceRecord.query.filter(
        AttendanceRecord.timestamp.between(start_of_day, end_of_day),
        AttendanceRecord.tipe_absen.contains('masuk')
    ).join(User).filter(User.role == 'user').all()

    # Hitung statistik dari data yang sudah diambil
    hadir_hari_ini_count = len(set(rec.user_id for rec in records_masuk_hari_ini))
    terlambat_hari_ini = sum(1 for rec in records_masuk_hari_ini if rec.timestamp.time() > batas_terlambat)
    tidak_hadir_hari_ini = total_pegawai - hadir_hari_ini_count
    
    statistik = {
        'total_pegawai': total_pegawai,
        'hadir_hari_ini': hadir_hari_ini_count,
        'tidak_hadir_hari_ini': tidak_hadir_hari_ini,
        'terlambat_hari_ini': terlambat_hari_ini
    }

    # --- 2. Logika Tabel Kehadiran (dengan status terlambat) ---
    all_users = User.query.filter_by(role='user').all()
    all_records_hari_ini = AttendanceRecord.query.filter(AttendanceRecord.timestamp.between(start_of_day, end_of_day)).all()

    kehadiran_dict = {}
    for record in all_records_hari_ini:
        if record.user_id not in kehadiran_dict:
            kehadiran_dict[record.user_id] = {'masuk': None, 'pulang': None}
        if 'masuk' in record.tipe_absen:
            kehadiran_dict[record.user_id]['masuk'] = record
        elif 'pulang' in record.tipe_absen:
            kehadiran_dict[record.user_id]['pulang'] = record

    detail_kehadiran = []
    for user in all_users:
        data = kehadiran_dict.get(user.id)
        status = "Belum Absen"
        jam_masuk = None
        jam_pulang = None
        
        if data:
            jam_masuk = data.get('masuk')
            jam_pulang = data.get('pulang')
            if jam_masuk:
                # PERBAIKAN: Dianggap Hadir di tabel, meskipun terlambat
                status = "Hadir"
            if jam_pulang:
                status = "Sudah Pulang"

        detail_kehadiran.append({
            'user': user,
            'jam_masuk': jam_masuk,
            'jam_pulang': jam_pulang,
            'status': status
        })

    return render_template('admin/admin_dashboard.html', statistik=statistik, detail_kehadiran=detail_kehadiran, users=all_users, now=datetime.now())

@app.route('/admin/add_user', methods=['GET', 'POST'])
@admin_required
def admin_add_user():
    if request.method == 'POST':
        # Ambil semua data dari form
        nama = request.form.get('nama')
        nip = request.form.get('nip')
        password = request.form.get('password')
        jabatan = request.form.get('jabatan')
        role = request.form.get('role')

        # Validasi
        if not nama or not nip or not password:
            flash('Nama, NIP, dan Password awal wajib diisi.', 'danger')
            return redirect(url_for('admin_add_user'))

        if User.query.filter_by(nip=nip).first():
            flash('NIP sudah terdaftar.', 'danger')
            return redirect(url_for('admin_add_user'))

        # Enkripsi password
        hashed_password = generate_password_hash(password)

        # Buat user baru (face_embedding dikosongkan, user harus setup sendiri)
        new_user = User(
            nama=nama,
            nip=nip,
            password_hash=hashed_password,
            jabatan=jabatan,
            role=role
        )
        db.session.add(new_user)
        db.session.commit()

        flash(f'Pengguna {nama} berhasil dibuat.', 'success')
        return redirect(url_for('admin_dashboard'))
    
    # Tampilkan halaman form jika metodenya GET
    return render_template('admin/admin_add_user.html')

@app.route('/admin/edit_user/<int:user_id>', methods=['GET', 'POST'])
@admin_required
def admin_edit_user(user_id):
    user_to_edit = User.query.get_or_404(user_id)
    if request.method == 'POST':
        # Ambil data baru dari form
        user_to_edit.nama = request.form['nama']
        user_to_edit.nip = request.form['nip']
        user_to_edit.jabatan = request.form['jabatan']
        user_to_edit.role = request.form['role']
        
        # Simpan perubahan ke database
        db.session.commit()
        flash(f'Data pengguna {user_to_edit.nama} berhasil diperbarui.', 'success')
        return redirect(url_for('admin_dashboard'))

    return render_template('admin/admin_edit_user.html', user=user_to_edit)

@app.route('/admin/delete_user/<int:user_id>', methods=['POST'])
@admin_required
def admin_delete_user(user_id):
    user_to_delete = User.query.get_or_404(user_id)
    
    # Hapus dulu semua record absensinya untuk menghindari error
    AttendanceRecord.query.filter_by(user_id=user_id).delete()
    
    # Hapus user
    db.session.delete(user_to_delete)
    db.session.commit()
    
    flash(f'Pengguna {user_to_delete.nama} dan semua riwayat absensinya telah dihapus.', 'success')
    return redirect(url_for('admin_dashboard'))

@app.route('/admin/rekap_kehadiran')
@admin_required
def admin_rekap_kehadiran():
    periode = request.args.get('periode', 'bulanan')
    today_iso = date.today().isoformat()
    
    # --- PERBAIKAN LOGIKA PENGAMBILAN TANGGAL ---
    if periode == 'manual':
        start_date_str = request.args.get('tanggal_mulai', today_iso)
        end_date_str = request.args.get('tanggal_akhir', today_iso)
    else:
        # Untuk mingguan, bulanan, tahunan, gunakan satu tanggal acuan
        end_date_str = request.args.get('tanggal_akhir_otomatis', today_iso)
        start_date_str = end_date_str # Inisialisasi start_date sama dengan end_date

    try:
        start_date = date.fromisoformat(start_date_str)
        end_date = date.fromisoformat(end_date_str)
    except (ValueError, TypeError):
        start_date = end_date = date.today()

    # Tentukan rentang tanggal berdasarkan periode
    if periode == 'mingguan':
        # Gunakan end_date (tanggal acuan) untuk menghitung awal minggu
        start_date = end_date - timedelta(days=end_date.weekday())
        end_date = start_date + timedelta(days=6)
        judul_rekap = f"Mingguan ({start_date.strftime('%d %b')} - {end_date.strftime('%d %b %Y')})"
    elif periode == 'bulanan':
        start_date = end_date.replace(day=1)
        _, last_day = monthrange(end_date.year, end_date.month)
        end_date = end_date.replace(day=last_day)
        judul_rekap = f"Bulanan ({start_date.strftime('%B %Y')})"
    elif periode == 'tahunan':
        start_date = end_date.replace(month=1, day=1)
        end_date = end_date.replace(month=12, day=31)
        judul_rekap = f"Tahunan ({start_date.year})"
    else: # periode == 'manual'
        judul_rekap = f"Manual ({start_date.strftime('%d %b %Y')} - {end_date.strftime('%d %b %Y')})"

    # --- SISA LOGIKA TETAP SAMA ---
    total_hari_kerja = 0
    current_date = start_date
    while current_date <= end_date:
        if current_date.weekday() < 5:
            total_hari_kerja += 1
        current_date += timedelta(days=1)

    users = User.query.filter_by(role='user').all()
    rekap_data = []

    for user in users:
        jumlah_hadir = db.session.query(func.count(func.distinct(func.date(AttendanceRecord.timestamp)))).            filter(
                AttendanceRecord.user_id == user.id,
                func.date(AttendanceRecord.timestamp).between(start_date, end_date),
                AttendanceRecord.tipe_absen.contains('masuk')
            ).scalar()
        
        user_records = AttendanceRecord.query.filter(
            AttendanceRecord.user_id == user.id,
            func.date(AttendanceRecord.timestamp).between(start_date, end_date)
        ).order_by(AttendanceRecord.timestamp.asc()).all()
        
        jumlah_alpa = total_hari_kerja - jumlah_hadir
        persentase = (jumlah_hadir / total_hari_kerja * 100) if total_hari_kerja > 0 else 0

        # --- PERBAIKAN STRUKTUR DATA ---
        # Data dikembalikan ke format flat agar kompatibel dengan template lama,
        # sambil tetap menyertakan data baru ('id' dan 'records').
        rekap_data.append({
            'id': user.id,
            'nama': user.nama,
            'nip': user.nip,
            'hadir': jumlah_hadir,
            'alpa': jumlah_alpa,
            'persentase': round(persentase, 2),
            'records': user_records
        })

    return render_template('admin/admin_rekap_kehadiran.html', 
                            rekap_data=rekap_data, 
                            judul_rekap=judul_rekap,
                            periode=periode,
                            tanggal_mulai=start_date.isoformat(),
                            tanggal_akhir=end_date.isoformat())

@app.route('/admin/export_excel')
@admin_required
def admin_export_excel():
    # --- BAGIAN 1: MENYALIN LOGIKA PENGAMBILAN DATA ---
    # Kode ini disalin persis dari fungsi admin_rekap_kehadiran()
    # untuk memastikan data yang diekspor selalu konsisten.
    
    periode = request.args.get('periode', 'bulanan')
    today_iso = date.today().isoformat()
    
    if periode == 'manual':
        start_date_str = request.args.get('tanggal_mulai', today_iso)
        end_date_str = request.args.get('tanggal_akhir', today_iso)
    else:
        end_date_str = request.args.get('tanggal_akhir_otomatis', today_iso)
        start_date_str = end_date_str

    try:
        start_date = date.fromisoformat(start_date_str)
        end_date = date.fromisoformat(end_date_str)
    except (ValueError, TypeError):
        start_date = end_date = date.today()

    if periode == 'mingguan':
        start_date = end_date - timedelta(days=end_date.weekday())
        end_date = start_date + timedelta(days=6)
    elif periode == 'bulanan':
        start_date = end_date.replace(day=1)
        _, last_day = monthrange(end_date.year, end_date.month)
        end_date = end_date.replace(day=last_day)
    elif periode == 'tahunan':
        start_date = end_date.replace(month=1, day=1)
        end_date = end_date.replace(month=12, day=31)

    total_hari_kerja = 0
    current_date = start_date
    while current_date <= end_date:
        if current_date.weekday() < 5:
            total_hari_kerja += 1
        current_date += timedelta(days=1)

    users = User.query.filter_by(role='user').all()
    rekap_data = []

    for user in users:
        jumlah_hadir = db.session.query(func.count(func.distinct(func.date(AttendanceRecord.timestamp)))).filter(
            AttendanceRecord.user_id == user.id,
            func.date(AttendanceRecord.timestamp).between(start_date, end_date),
            AttendanceRecord.tipe_absen.contains('masuk')
        ).scalar()
        
        jumlah_alpa = total_hari_kerja - jumlah_hadir
        persentase = (jumlah_hadir / total_hari_kerja * 100) if total_hari_kerja > 0 else 0

        rekap_data.append({
            'nama': user.nama,
            'nip': user.nip,
            'hadir': jumlah_hadir,
            'alpa': jumlah_alpa,
            'persentase': round(persentase, 2)
        })

    # --- BAGIAN 2: MEMBUAT FILE EXCEL ---
    wb = Workbook()
    ws = wb.active
    ws.title = "Rekap Kehadiran"

    # Buat Header
    headers = ["Nama Pegawai", "NIP", "Jumlah Hadir", "Jumlah Alpa", "Persentase Kehadiran (%)"]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal='center')

    # Isi Data
    for data in rekap_data:
        ws.append([data['nama'], data['nip'], data['hadir'], data['alpa'], data['persentase']])
    
    # Atur lebar kolom agar otomatis
    for col in ws.columns:
        max_length = 0
        column = col[0].column_letter
        for cell in col:
            try:
                if len(str(cell.value)) > max_length:
                    max_length = len(str(cell.value))
            except:
                pass
        adjusted_width = (max_length + 2)
        ws.column_dimensions[column].width = adjusted_width

    # Simpan file ke buffer memori
    excel_buffer = io.BytesIO()
    wb.save(excel_buffer)
    excel_buffer.seek(0)

    return send_file(
        excel_buffer,
        as_attachment=True,
        download_name='rekap_kehadiran.xlsx',
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )

@app.route('/admin/manage_photos', methods=['GET', 'POST'])
@admin_required
def admin_manage_photos():
    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'add_category':
            category_name = request.form.get('category_name')
            if category_name and not Category.query.filter_by(name=category_name).first():
                new_category = Category(name=category_name)
                db.session.add(new_category)
                db.session.commit()
                flash('Kategori baru berhasil ditambahkan.', 'success')
            else:
                flash('Nama kategori sudah ada atau tidak valid.', 'danger')

        elif action == 'upload_photo':
            photo_file = request.files.get('photo')
            caption = request.form.get('caption')
            category_id = request.form.get('category_id')
            if category_id == '':
                category_id = None

            if photo_file and photo_file.filename != '':
                filename = secure_filename(photo_file.filename)
                photo_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
                photo_file.save(photo_path)

                new_photo = EventPhoto(
                    filename=filename,
                    caption=caption,
                    category_id=category_id,
                    uploader_user_id=session['user_id']
                )
                db.session.add(new_photo)
                db.session.commit()

                try:
                    dfs_list = DeepFace.find(
                        img_path=photo_path,
                        db_path="face_db",
                        model_name='ArcFace',
                        enforce_detection=False
                    )
                    
                    recognized_nips = recognize_faces_in_photo(photo_path)
            
                    # Simpan hasil deteksi yang sudah divalidasi
                    if recognized_nips:
                        for nip in recognized_nips:
                            user = User.query.filter_by(nip=nip).first()
                            if user:
                                recognition = PhotoRecognition(photo_id=new_photo.id, user_id=user.id)
                                db.session.add(recognition)
                        db.session.commit()
                    
                    flash(f'Foto berhasil diunggah dan {len(recognized_nips)} wajah terdeteksi (dengan verifikasi).', 'success')
                except Exception as e:
                    flash(f'Foto diunggah, tapi gagal melakukan deteksi wajah: {e}', 'warning')
        
        return redirect(url_for('admin_manage_photos'))

    # --- PERUBAHAN LOGIKA UNTUK FILTER ---
    filter_category_id = request.args.get('filter', 'all')
    
    photos_query = EventPhoto.query # Mulai dengan query dasar
    
    if filter_category_id != 'all' and filter_category_id.isdigit():
        photos_query = photos_query.filter_by(category_id=int(filter_category_id))

    # Eksekusi query yang sudah difilter
    photos = photos_query.order_by(EventPhoto.created_at.desc()).all()
    # --- AKHIR PERUBAHAN ---

    categories = Category.query.all()
    
    return render_template(
        'admin/admin_manage_photos.html', 
        categories=categories, 
        photos=photos, 
        current_filter=filter_category_id
    )

@app.route('/admin/edit_photo/<int:photo_id>', methods=['GET', 'POST'])
@admin_required
def admin_edit_photo(photo_id):
    photo = EventPhoto.query.get_or_404(photo_id)
    categories = Category.query.all()
    if request.method == 'POST':
        photo.caption = request.form.get('caption')
        photo.category_id = request.form.get('category_id') if request.form.get('category_id') else None
        db.session.commit()
        flash('Data foto berhasil diperbarui.', 'success')
        return redirect(url_for('admin_manage_photos'))
    return render_template('admin/admin_edit_photo.html', photo=photo, categories=categories)

@app.route('/admin/delete_photo/<int:photo_id>', methods=['POST'])
@admin_required
def admin_delete_photo(photo_id):
    photo = EventPhoto.query.get_or_404(photo_id)
    # Hapus file fisik dari server (ganti dengan logika GCS saat deploy)
    try:
        os.remove(os.path.join(app.config['UPLOAD_FOLDER'], photo.filename))
    except OSError as e:
        flash(f'Gagal menghapus file fisik: {e}', 'warning')
    
    # Hapus record dari database (termasuk dari photo_recognitions karena ada cascade delete)
    db.session.delete(photo)
    db.session.commit()
    flash('Foto kegiatan berhasil dihapus.', 'success')
    return redirect(url_for('admin_manage_photos'))

@app.route('/admin/delete_category/<int:category_id>', methods=['POST'])
@admin_required
def admin_delete_category(category_id):
    category_to_delete = Category.query.get_or_404(category_id)

    # Hapus kategori
    db.session.delete(category_to_delete)
    db.session.commit()

    flash(f'Kategori "{category_to_delete.name}" telah dihapus.', 'success')
    return redirect(url_for('admin_manage_photos'))

@app.route('/admin/recheck_photos', methods=['POST'])
@admin_required
def admin_recheck_photos():
    try:
        # Hapus cache untuk memastikan pemindaian ulang yang bersih
        db_path = "face_db"
        cache_file = os.path.join(db_path, "representations_arcface.pkl")
        if os.path.exists(cache_file):
            os.remove(cache_file)
            print("Cache DeepFace dihapus untuk pemindaian ulang.")

        all_photos = EventPhoto.query.all()
        total_new_recognitions = 0

        for photo in all_photos:
            photo_path = os.path.join(app.config['UPLOAD_FOLDER'], photo.filename)
            if not os.path.exists(photo_path):
                continue

            # Hapus semua data pengenalan lama untuk foto ini
            PhotoRecognition.query.filter_by(photo_id=photo.id).delete()
            
            # Gunakan fungsi bantu yang sudah diperbaiki
            recognized_nips = recognize_faces_in_photo(photo_path)
            
            # Simpan hasil deteksi yang baru
            if recognized_nips:
                for nip in recognized_nips:
                    user = User.query.filter_by(nip=nip).first()
                    if user:
                        new_recognition = PhotoRecognition(photo_id=photo.id, user_id=user.id)
                        db.session.add(new_recognition)
                total_new_recognitions += len(recognized_nips) # Hitung total
        
        db.session.commit()
        flash(f'Pengecekan ulang selesai. {total_new_recognitions} total pengenalan wajah ditemukan/diperbarui.', 'success')

    except Exception as e:
        db.session.rollback()
        flash(f'Terjadi error saat pengecekan ulang: {str(e)}', 'danger')

    return redirect(url_for('admin_manage_photos'))

# --- API UNTUK ABSENSI (tetap sama) ---
# Ganti seluruh fungsi @app.route('/absen', ...) Anda dengan ini

@app.route('/absen', methods=['POST'])
@login_required
def absen():
    # Validasi awal
    if 'user_id' not in session:
        return jsonify({'success': False, 'message': 'Sesi tidak valid. Silakan login ulang.'}), 401

    data = request.get_json()
    if not data:
        return jsonify({'success': False, 'message': 'Request tidak valid.'}), 400

    user_id = data.get('user_id')
    user_lat = data.get('latitude')
    user_lon = data.get('longitude')
    
    # Validasi bahwa user yang absen adalah user yang sedang login
    if user_id != session['user_id']:
        return jsonify({'success': False, 'message': 'Error: Percobaan absen untuk pengguna lain.'}), 403

    # --- PENAMBAHAN: LOGIKA GEOFENCING ---
    try:
        # Ambil pengaturan dari database
        office_lat_setting = Setting.query.filter_by(setting_key='office_latitude').first()
        office_lon_setting = Setting.query.filter_by(setting_key='office_longitude').first()
        allowed_radius_setting = Setting.query.filter_by(setting_key='allowed_radius_meters').first()

        if not all([office_lat_setting, office_lon_setting, allowed_radius_setting]):
                return jsonify({'success': False, 'message': 'Pengaturan lokasi kantor belum diatur oleh admin.'}), 500

        office_lat = float(office_lat_setting.setting_value)
        office_lon = float(office_lon_setting.setting_value)
        allowed_radius = int(allowed_radius_setting.setting_value)

        # Definisikan titik lokasi
        lokasi_kantor = (office_lat, office_lon)
        lokasi_pengguna = (user_lat, user_lon)

        # Hitung jarak dalam meter
        jarak_ke_kantor = geodesic(lokasi_kantor, lokasi_pengguna).meters

        # Cek apakah jarak melebihi radius
        if jarak_ke_kantor > allowed_radius:
            return jsonify({
                'success': False,
                'message': f'Lokasi Anda berada {int(jarak_ke_kantor)} meter dari kantor. Anda harus berada dalam radius {allowed_radius} meter untuk absen.'
            }), 400

    except Exception as e:
        return jsonify({'success': False, 'message': f'Gagal memvalidasi lokasi: {str(e)}'}), 500
    # --- AKHIR DARI LOGIKA GEOFENCING ---

    # --- PENAMBAHAN: LOGIKA PENGECEKAN JAM ABSEN ---
    try:
        # Ambil pengaturan jam dari database
        awal_masuk = time.fromisoformat(Setting.query.filter_by(setting_key='batas_awal_masuk').first().setting_value)
        akhir_masuk = time.fromisoformat(Setting.query.filter_by(setting_key='batas_akhir_masuk').first().setting_value)
        awal_pulang = time.fromisoformat(Setting.query.filter_by(setting_key='batas_awal_pulang').first().setting_value)
        akhir_pulang = time.fromisoformat(Setting.query.filter_by(setting_key='batas_akhir_pulang').first().setting_value)

        waktu_sekarang = datetime.now().time()
        tipe_absen = data.get('tipe_absen')

        # Cek validasi waktu berdasarkan tipe absen
        if 'masuk' in tipe_absen:
            if not (awal_masuk <= waktu_sekarang <= akhir_masuk):
                return jsonify({'success': False, 'message': f'Absen masuk hanya bisa dilakukan antara jam {awal_masuk.strftime("%H:%M")} - {akhir_masuk.strftime("%H:%M")}.'}), 400
        elif 'pulang' in tipe_absen:
            if not (awal_pulang <= waktu_sekarang <= akhir_pulang):
                return jsonify({'success': False, 'message': f'Absen pulang hanya bisa dilakukan antara jam {awal_pulang.strftime("%H:%M")} - {akhir_pulang.strftime("%H:%M")}.'}), 400

    except Exception as e:
        return jsonify({'success': False, 'message': f'Gagal memvalidasi waktu absen: {str(e)}'}), 500
    # --- AKHIR DARI LOGIKA PENGECEKAN JAM ABSEN ---

    user = User.query.get(user_id)
    if not user or not user.face_embedding:
        return jsonify({'success': False, 'message': 'Data wajah pengguna tidak ditemukan.'}), 404
    
    # Proses gambar
    try:
        image_data_url = data['image_data']
        header, encoded = image_data_url.split(',', 1)
        image_data = base64.b64decode(encoded)
        
        timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        foto_filename = f"{user_id}_{timestamp_str}.jpg"
        foto_path = os.path.join(app.config['UPLOAD_FOLDER'], foto_filename)
        
        with open(foto_path, 'wb') as f:
            f.write(image_data)
    except Exception as e:
        return jsonify({'success': False, 'message': f'Error memproses gambar: {str(e)}'}), 500

    # Verifikasi Wajah
    try:
        embedding_selfie = DeepFace.represent(
            img_path=foto_path, 
            model_name='ArcFace', 
            enforce_detection=False
        )[0]['embedding']

        embedding_db = np.array(eval(user.face_embedding))
        jarak = cosine(embedding_selfie, embedding_db)
        THRESHOLD = 0.40

        if jarak <= THRESHOLD:
            new_attendance = AttendanceRecord(
                user_id=user_id,
                tipe_absen=data.get('tipe_absen'),
                timestamp=datetime.now(),
                latitude=data.get('latitude'),
                longitude=data.get('longitude'),
                foto_absen=foto_filename,
                skor_kemiripan=jarak,
                keterangan = data.get('keterangan')
            )
            db.session.add(new_attendance)
            db.session.commit()
            return jsonify({'success': True, 'message': f'Absen berhasil! Jarak kemiripan: {jarak:.4f}'})
        else:
            os.remove(foto_path)
            return jsonify({'success': False, 'message': f'Verifikasi gagal. Wajah tidak cocok. Jarak: {jarak:.4f}'})

    except Exception as e:
        if os.path.exists(foto_path):
            os.remove(foto_path)
        return jsonify({'success': False, 'message': f'Error saat verifikasi wajah: {str(e)}'}), 500

@app.route('/admin/settings', methods=['GET', 'POST'])
@admin_required
def admin_settings():
    if request.method == 'POST':
        try:
            # Daftar semua kunci (key) yang akan diupdate
            keys_to_update = {
                'office_latitude': request.form['latitude'],
                'office_longitude': request.form['longitude'],
                'allowed_radius_meters': request.form['radius'],
                'batas_awal_masuk': request.form['awal_masuk'],
                'batas_akhir_masuk': request.form['akhir_masuk'],
                'batas_awal_pulang': request.form['awal_pulang'],
                'batas_akhir_pulang': request.form['akhir_pulang'],
                'batas_waktu_terlambat': request.form['terlambat']
            }

            # Lakukan update dalam satu perulangan
            for key, value in keys_to_update.items():
                setting = Setting.query.filter_by(setting_key=key).first()
                if setting:
                    setting.setting_value = value
            
            # --- LOGIKA UPLOAD LOGO BARU ---
            if 'app_logo' in request.files:
                file = request.files['app_logo']
                if file.filename != '':
                    # Simpan file logo baru
                    filename = secure_filename(file.filename)
                    logo_path = os.path.join(app.config['UPLOAD_FOLDER'], 'logo', filename)
                    file.save(logo_path)

                    # Update nama file di database
                    logo_setting = Setting.query.filter_by(setting_key='app_logo').first()
                    if logo_setting:
                        logo_setting.setting_value = filename
            # --- AKHIR LOGIKA LOGO ---
            
            db.session.commit()
            flash('Pengaturan berhasil diperbarui.', 'success')
        except Exception as e:
            db.session.rollback() # Batalkan perubahan jika ada error
            flash(f'Gagal memperbarui pengaturan: {str(e)}', 'danger')
        
        return redirect(url_for('admin_settings'))

    # Ambil data saat ini untuk ditampilkan di form (logika ini tetap sama)
    settings = Setting.query.all()
    settings_dict = {s.setting_key: s.setting_value for s in settings}
    
    return render_template('admin/admin_settings.html', settings=settings_dict)

# --- INISIALISASI APLIKASI ---
# di main.py (paling bawah)
if __name__ == '__main__':
    with app.app_context():
        db.create_all()
        if not User.query.filter_by(role='admin').first():
            print("Membuat akun admin default...")
            admin_nip = "admin"
            admin_pass = "admin123"
            hashed_pass = generate_password_hash(admin_pass)
            admin_user = User(nama="Admin Utama", nip=admin_nip, password_hash=hashed_pass, role='admin')
            db.session.add(admin_user)
            db.session.commit()
            print(f"Admin dibuat. NIP: {admin_nip}, Pass: {admin_pass}")
            print("HARAP SEGERA UBAH PASSWORD ADMIN!")
    # Jalankan di 0.0.0.0:8080 jika lokal tidak meng-override PORT
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)), debug=os.environ.get("FLASK_DEBUG","false")=="true")