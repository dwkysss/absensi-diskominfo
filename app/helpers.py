import os
import json
import logging
import random
import io
import pytz
import numpy as np
import cv2
from datetime import datetime
from functools import wraps
from flask import current_app, session, request, jsonify, flash, redirect, url_for
from werkzeug.utils import secure_filename
from deepface import DeepFace
from scipy.spatial.distance import cosine
from geopy.geocoders import Nominatim
from app.models import User

# Inisialisasi
tz_wib = pytz.timezone('Asia/Jakarta')
geolocator = Nominatim(user_agent="absensi_app")

# --- Decorators ---
def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            if 'application/json' in request.headers.get('Accept', ''):
                return jsonify({'success': False, 'message': 'Sesi berakhir, silakan login kembali.'}), 401
            flash('Anda harus login untuk mengakses halaman ini.', 'warning')
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'role' not in session or session.get('role') != 'admin':
            flash('Akses ditolak. Halaman ini khusus untuk admin.', 'danger')
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated_function

# --- Helper Tanggal ---
def format_to_wib(utc_dt):
    if not utc_dt:
        return ""
    try:
        utc_dt = utc_dt.replace(tzinfo=pytz.utc)
        wib_dt = utc_dt.astimezone(tz_wib)
        return wib_dt.strftime('%d %b %Y, %H:%M')
    except Exception as e:
        return str(utc_dt)

# --- Helper File ---
def upload_to_local(file_stream, sub_folder_name, original_filename):
    folder = os.path.join(current_app.config['BASE_UPLOAD_FOLDER'], sub_folder_name)
    file_stream.seek(0)
    content = file_stream.read()
    filename = secure_filename(original_filename)
    unique_filename = f"{datetime.utcnow().strftime('%Y%m%d%H%M%S')}_{filename}"
    save_path = os.path.join(folder, unique_filename)
    try:
        with open(save_path, 'wb') as f:
            f.write(content)
        return os.path.join('uploads_local', sub_folder_name, unique_filename).replace('\\', '/')
    except Exception as e:
        current_app.logger.error(f"Error upload: {e}")
        return None

def delete_from_local(relative_path):
    if not relative_path or relative_path.startswith('http') or relative_path.startswith('/'):
        return True 
    absolute_path = os.path.join(current_app.root_path, 'static', relative_path)
    try:
        if os.path.exists(absolute_path):
            os.remove(absolute_path)
            return True
        return False
    except Exception as e:
        return False

# --- Helper DeepFace / AI ---
def get_all_user_embeddings():
    users_with_embedding = User.query.filter(User.face_embedding.isnot(None)).all()
    embeddings_dict = {}
    for user in users_with_embedding:
        try:
            embedding = json.loads(user.face_embedding)
            embeddings_dict[user.nip] = embedding
        except:
            continue
    return embeddings_dict

def get_face_embedding_from_image(img_data_or_path, is_bytes=False, enforce_detection=True):
    try:
        if is_bytes:
            np_array = np.frombuffer(img_data_or_path, np.uint8)
            img_array = cv2.imdecode(np_array, cv2.IMREAD_COLOR)
            if img_array is None: raise ValueError("Gagal membaca gambar.")
            img_path = img_array 
        else: 
            img_path = img_data_or_path 
            if not os.path.exists(img_path): raise FileNotFoundError(f"File: {img_path}")
        
        embedding_objs = DeepFace.represent(
            img_path=img_path, model_name='ArcFace', 
            enforce_detection=enforce_detection, detector_backend='opencv'
        )
        if embedding_objs and 'embedding' in embedding_objs[0]:
            return embedding_objs[0]['embedding']
        else:
            raise ValueError('Tidak ada wajah terdeteksi.')
    except Exception as e:
        raise ValueError(f"Gagal memproses wajah: {str(e)}")

def recognize_faces_in_photo_local(photo_path_relative):
    try:
        absolute_path = os.path.join(current_app.root_path, 'static', photo_path_relative)
        source_embeddings = DeepFace.represent(
            img_path=absolute_path, model_name='ArcFace', 
            enforce_detection=False, detector_backend='opencv'
        )
        if not source_embeddings: return [] 
        db_embeddings = get_all_user_embeddings()
        if not db_embeddings: return []
        
        recognized_faces = [] 
        threshold = 0.5 
        for face in source_embeddings:
            if "embedding" not in face: continue
            source_embedding = np.array(face["embedding"])
            min_distance = float('inf')
            best_match_nip = None
            for nip, target_embedding in db_embeddings.items():
                target_embedding_np = np.array(target_embedding)
                distance = cosine(source_embedding, target_embedding_np)
                if distance < min_distance:
                    min_distance = distance
                    best_match_nip = nip
            if min_distance < threshold:
                recognized_faces.append({'nip': best_match_nip, 'box': face["facial_area"]})
        return recognized_faces
    except Exception as e:
        current_app.logger.error(f"Error deteksi: {e}")
        return []

# --- Helper Lokasi & Captcha ---
def get_address_from_coords(lat, lon):
    if lat is None or lon is None: return "Lokasi tidak tercatat"
    try:
        location = geolocator.reverse((lat, lon), exactly_one=True, timeout=10)
        return location.address if location else "Alamat tidak ditemukan"
    except: return "Gagal mengambil nama lokasi"

def generate_captcha_text():
    chars = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789'
    return ''.join(random.choice(chars) for _ in range(6))