from flask import Blueprint, render_template, request, jsonify, redirect, url_for, flash, session

# =========================================================
# DEFINISI BLUEPRINT (INI YANG SEBELUMNYA HILANG/ERROR)
# =========================================================
user_bp = Blueprint('user', __name__)
# =========================================================

from app.extensions import db
from app.models import User, AttendanceRecord, Setting, EventPhoto, PhotoRecognition, Category
from app.helpers import (login_required, tz_wib, get_address_from_coords, 
                         get_face_embedding_from_image, upload_to_local, 
                         delete_from_local, recognize_faces_in_photo_local)
from datetime import datetime, time, timedelta
from calendar import monthrange
import pytz
import base64
import json
import numpy as np
from scipy.spatial.distance import cosine
import io
from sqlalchemy import func


@user_bp.route('/dashboard')
@login_required
def dashboard():
    if session.get('role') == 'admin': return redirect(url_for('admin.dashboard'))
    user_id = session['user_id']
    user = User.query.get(user_id)
    show_tour = not user.has_completed_tour
    
    now_wib = datetime.now(tz_wib)
    today_wib = now_wib.date()
    today_start_utc = tz_wib.localize(datetime.combine(today_wib, time.min)).astimezone(pytz.utc)
    today_end_utc = tz_wib.localize(datetime.combine(today_wib, time.max)).astimezone(pytz.utc)

    absen_masuk = AttendanceRecord.query.filter(AttendanceRecord.user_id == user_id, AttendanceRecord.tipe_absen == 'masuk', AttendanceRecord.timestamp.between(today_start_utc, today_end_utc)).first()
    absen_pulang = AttendanceRecord.query.filter(AttendanceRecord.user_id == user_id, AttendanceRecord.tipe_absen == 'pulang', AttendanceRecord.timestamp.between(today_start_utc, today_end_utc)).first()

    durasi_kerja = None
    if absen_masuk and absen_pulang:
        durasi = absen_pulang.timestamp - absen_masuk.timestamp
        total_seconds = int(durasi.total_seconds())
        hours, remainder = divmod(total_seconds, 3600)
        minutes, _ = divmod(remainder, 60)
        durasi_kerja = f"{hours} jam {minutes} menit"
        
    status = "Belum Absen"
    if absen_masuk: status = "Sudah Absen Masuk"
    if absen_pulang: status = "Selesai Bekerja"
    
    ringkasan = {'status': status, 'jam_masuk': absen_masuk.timestamp if absen_masuk else None, 'jam_pulang': absen_pulang.timestamp if absen_pulang else None, 'durasi': durasi_kerja}
    riwayat = AttendanceRecord.query.filter_by(user_id=user_id).order_by(AttendanceRecord.timestamp.desc()).limit(5).all()
    
    return render_template('dashboard.html', user=user, ringkasan=ringkasan, riwayat=riwayat, now=now_wib, show_tour=show_tour)

@user_bp.route('/mark-tour-as-seen', methods=['POST'])
@login_required
def mark_tour_as_seen():
    user = User.query.get(session['user_id'])
    if user:
        user.has_completed_tour = True
        db.session.commit()
        return jsonify({'success': True})
    return jsonify({'success': False}), 404

@user_bp.route('/get-address/<float:lat>/<float:lon>')
@login_required
def get_address(lat, lon):
    return jsonify({'success': True, 'address': get_address_from_coords(lat, lon)})

@user_bp.route('/kehadiran')
@login_required
def kehadiran():
    user = User.query.get(session['user_id'])
    now_wib = datetime.now(tz_wib)
    today_wib = now_wib.date()
    today_start_utc = tz_wib.localize(datetime.combine(today_wib, time.min)).astimezone(pytz.utc)
    today_end_utc = tz_wib.localize(datetime.combine(today_wib, time.max)).astimezone(pytz.utc)

    absen_masuk = AttendanceRecord.query.filter(AttendanceRecord.user_id == user.id, AttendanceRecord.tipe_absen == 'masuk', AttendanceRecord.timestamp.between(today_start_utc, today_end_utc)).first()
    absen_pulang = AttendanceRecord.query.filter(AttendanceRecord.user_id == user.id, AttendanceRecord.tipe_absen == 'pulang', AttendanceRecord.timestamp.between(today_start_utc, today_end_utc)).first()
    
    return render_template('kehadiran.html', user=user, absen_masuk=absen_masuk, absen_pulang=absen_pulang)

@user_bp.route('/proses_absensi', methods=['POST'])
@login_required
def proses_absensi():
    user_id = session['user_id']
    user = User.query.get(user_id)
    data = request.get_json()
    tipe_absen = data.get('tipe_absen')
    image_data_url = data.get('image')

    if not all([tipe_absen, image_data_url]):
        return jsonify({'success': False, 'message': 'Data tidak lengkap.'}), 400

    settings_db = Setting.query.all()
    settings = {s.setting_key: s.setting_value for s in settings_db}
    def to_time(key, default):
        try: return time.fromisoformat(settings.get(key, default))
        except: return time.fromisoformat(default)
    
    now_wib_time = datetime.now(tz_wib).time()
    if tipe_absen == 'masuk':
        start = to_time('batas_awal_masuk', '07:00:00')
        end = to_time('batas_akhir_masuk', '10:00:00')
        if not (start <= now_wib_time <= end): return jsonify({'success': False, 'message': f'Absen Masuk hanya {start.strftime("%H:%M")} - {end.strftime("%H:%M")}'}), 400
    elif tipe_absen == 'pulang':
        start = to_time('batas_awal_pulang', '15:00:00')
        end = to_time('batas_akhir_pulang', '23:59:00')
        if not (start <= now_wib_time <= end): return jsonify({'success': False, 'message': f'Absen Pulang hanya {start.strftime("%H:%M")} - {end.strftime("%H:%M")}'}), 400

    try:
        header, encoded = image_data_url.split(",", 1)
        image_bytes = base64.b64decode(encoded)
        if not user.face_embedding: return jsonify({'success': False, 'message': 'Wajah belum terdaftar'}), 400
        
        target_embedding = np.array(json.loads(user.face_embedding))
        source_embedding = np.array(get_face_embedding_from_image(image_bytes, is_bytes=True))
        distance = cosine(source_embedding, target_embedding)
        
        if distance > 0.5: return jsonify({'success': False, 'message': f'Wajah tidak cocok ({distance:.2f})'}), 401
        
        unique_filename = f"user_{user_id}_{tipe_absen}.jpg"
        relative_path = upload_to_local(io.BytesIO(image_bytes), 'attendance', unique_filename)
        
        new_record = AttendanceRecord(
            user_id=user_id, tipe_absen=tipe_absen, timestamp=datetime.utcnow(),
            latitude=data.get('latitude'), longitude=data.get('longitude'),
            foto_absen=relative_path, skor_kemiripan=distance
        )
        db.session.add(new_record)
        db.session.commit()
        return jsonify({'success': True, 'message': f'Absen {tipe_absen} berhasil!'})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

@user_bp.route('/riwayat')
@login_required
def riwayat():
    user = User.query.get(session['user_id'])
    records = AttendanceRecord.query.filter_by(user_id=user.id).order_by(AttendanceRecord.timestamp.desc()).all()
    return render_template('riwayat.html', user=user, records=records)

@user_bp.route('/profil')
@login_required
def profil():
    user = User.query.get(session['user_id'])
    today = datetime.now(tz_wib).date()
    start_of_month = today.replace(day=1)
    _, last_day = monthrange(today.year, today.month)
    end_of_month = today.replace(day=last_day)
    
    hari_kerja = 0
    d = start_of_month
    while d <= today:
        if d.weekday() < 5: hari_kerja += 1
        d += timedelta(days=1)
        
    start_utc = tz_wib.localize(datetime.combine(start_of_month, time.min)).astimezone(pytz.utc)
    end_utc = tz_wib.localize(datetime.combine(end_of_month, time.max)).astimezone(pytz.utc)
    
    # Perbaikan logic count menggunakan SQLAlchemy func
    jumlah_hadir = AttendanceRecord.query.filter(
        AttendanceRecord.user_id == user.id, 
        AttendanceRecord.timestamp.between(start_utc, end_utc), 
        AttendanceRecord.tipe_absen.contains('masuk')
    ).count()
    
    persentase = (jumlah_hadir / hari_kerja * 100) if hari_kerja > 0 else 0
    statistik = {'hadir': jumlah_hadir, 'persentase': round(persentase, 2)}
    
    return render_template('profil.html', user=user, statistik=statistik, riwayat=AttendanceRecord.query.filter_by(user_id=user.id).order_by(AttendanceRecord.timestamp.desc()).limit(5).all())

@user_bp.route('/setup_wajah', methods=['GET', 'POST'])
@login_required
def setup_wajah():
    user = User.query.get(session['user_id'])
    if request.method == 'POST':
        photos = request.files.getlist('photos')
        list_embeddings = []
        try:
            for photo in photos:
                photo.seek(0)
                embedding = get_face_embedding_from_image(photo.read(), is_bytes=True)
                list_embeddings.append(embedding)
            if not list_embeddings: raise ValueError('Wajah tidak terdeteksi')
            
            master_embedding = np.mean(list_embeddings, axis=0).tolist()
            user.face_embedding = json.dumps(master_embedding)
            db.session.commit()
            flash('Data wajah disimpan!', 'success')
            return redirect(url_for('user.dashboard'))
        except Exception as e:
            flash(f'Error: {e}', 'danger')
    return render_template('setup_wajah.html')

@user_bp.route('/ganti_password', methods=['GET', 'POST'])
@login_required
def ganti_password():
    if request.method == 'POST':
        user = User.query.get(session['user_id'])
        if not user.check_password(request.form.get('password_lama')):
            flash('Password lama salah.', 'danger')
        elif request.form.get('password_baru') != request.form.get('konfirmasi_password'):
            flash('Password baru tidak cocok.', 'danger')
        else:
            user.set_password(request.form.get('password_baru'))
            db.session.commit()
            flash('Password diperbarui.', 'success')
            return redirect(url_for('user.profil'))
    return render_template('ganti_password.html')

@user_bp.route('/edit_profil', methods=['GET', 'POST'])
@login_required
def edit_profil():
    user = User.query.get(session['user_id'])
    if request.method == 'POST':
        user.nama = request.form.get('nama')
        user.email = request.form.get('email')
        user.jabatan = request.form.get('jabatan')
        file = request.files.get('foto_profil')
        if file and file.filename != '':
            if user.foto_profil and 'default' not in user.foto_profil: delete_from_local(user.foto_profil)
            path = upload_to_local(file, 'profile_pics', f"user_{user.id}_{file.filename}")
            if path: user.foto_profil = path
        db.session.commit()
        flash('Profil diperbarui.', 'success')
        return redirect(url_for('user.profil'))
    return render_template('edit_profil.html', user=user)

@user_bp.route('/gallery', methods=['GET', 'POST'])
@login_required
def gallery():
    user_id = session['user_id']
    if request.method == 'POST':
        photo_file = request.files.get('photo')
        if photo_file:
            path = upload_to_local(photo_file, 'gallery', f"user_{user_id}_{photo_file.filename}")
            if path:
                new_photo = EventPhoto(filename=path, caption=request.form.get('caption'), category_id=request.form.get('category_id'), uploader_user_id=user_id)
                db.session.add(new_photo)
                db.session.commit()
                
                faces = recognize_faces_in_photo_local(path)
                for face in faces:
                    u = User.query.filter_by(nip=face['nip']).first()
                    if u: db.session.add(PhotoRecognition(photo_id=new_photo.id, user_id=u.id, face_box=json.dumps(face['box'])))
                db.session.commit()
                flash(f'Foto diunggah, {len(faces)} wajah dikenali.', 'success')
            return redirect(url_for('user.gallery'))
            
    filter_by = request.args.get('filter', 'all')
    query = EventPhoto.query
    if filter_by == 'mine': query = query.join(PhotoRecognition).filter(PhotoRecognition.user_id == user_id).distinct()
    elif filter_by.isdigit(): query = query.filter(EventPhoto.category_id == int(filter_by))
    return render_template('gallery.html', photos=query.order_by(EventPhoto.created_at.desc()).all(), categories=Category.query.all(), current_filter=filter_by)

@user_bp.route('/gallery/delete/<int:photo_id>', methods=['POST'])
@login_required
def delete_gallery_photo(photo_id):
    photo = EventPhoto.query.get_or_404(photo_id)
    if photo.uploader_user_id == session['user_id'] or session.get('role') == 'admin':
        delete_from_local(photo.filename)
        PhotoRecognition.query.filter_by(photo_id=photo.id).delete()
        db.session.delete(photo)
        db.session.commit()
        flash('Foto dihapus.', 'success')
    return redirect(url_for('user.gallery'))

# Tambahkan ini di app/routes/user.py jika ingin fitur edit foto jalan
@user_bp.route('/gallery/edit/<int:photo_id>', methods=['GET', 'POST'])
@login_required
def edit_gallery_photo(photo_id):
    photo = EventPhoto.query.get_or_404(photo_id)
    if photo.uploader_user_id != session['user_id']:
        flash('Tidak ada izin edit.', 'danger')
        return redirect(url_for('user.gallery'))
    
    categories = Category.query.all()
    if request.method == 'POST':
        photo.caption = request.form.get('caption')
        photo.category_id = request.form.get('category_id') or None
        db.session.commit()
        flash('Foto diperbarui.', 'success')
        return redirect(url_for('user.gallery'))
        
    return render_template('edit_gallery_photo.html', photo=photo, categories=categories)