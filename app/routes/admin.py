from flask import Blueprint, render_template, request, redirect, url_for, flash, session, send_file, current_app
from app.extensions import db
from app.models import User, AttendanceRecord, Setting, EventPhoto, PhotoRecognition, Category
from app.helpers import admin_required, tz_wib, upload_to_local, delete_from_local, recognize_faces_in_photo_local
from datetime import datetime, time, date, timedelta
from calendar import monthrange
from werkzeug.utils import secure_filename
import pytz
import json
import io
import os
from PIL import Image
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment
from sqlalchemy import func

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')

@admin_bp.route('/dashboard')
@admin_required
def dashboard():
    now_wib = datetime.now(tz_wib)
    today_wib = now_wib.date()
    today_start_utc = tz_wib.localize(datetime.combine(today_wib, time.min)).astimezone(pytz.utc)
    today_end_utc = tz_wib.localize(datetime.combine(today_wib, time.max)).astimezone(pytz.utc)

    total_pegawai = User.query.filter_by(role='user', is_approved=True).count()
    records_masuk = AttendanceRecord.query.filter(AttendanceRecord.timestamp.between(today_start_utc, today_end_utc), AttendanceRecord.tipe_absen.contains('masuk')).join(User).filter(User.role=='user', User.is_approved==True).all()
    hadir_count = len(set(r.user_id for r in records_masuk))
    
    # Handle jika setting belum ada
    setting_terlambat = Setting.query.filter_by(setting_key='batas_waktu_terlambat').first()
    try:
        batas_terlambat = time.fromisoformat(setting_terlambat.setting_value) if setting_terlambat else time(8, 30)
    except:
        batas_terlambat = time(8, 30)

    terlambat = sum(1 for r in records_masuk if r.timestamp.replace(tzinfo=pytz.utc).astimezone(tz_wib).time() > batas_terlambat)
    
    kehadiran_dict = {}
    all_records = AttendanceRecord.query.filter(AttendanceRecord.timestamp.between(today_start_utc, today_end_utc)).all()
    for r in all_records:
        if r.user_id not in kehadiran_dict: kehadiran_dict[r.user_id] = {'masuk_time': '-', 'pulang_time': '-', 'masuk_record': None, 'pulang_record': None}
        wib_str = r.timestamp.replace(tzinfo=pytz.utc).astimezone(tz_wib).strftime('%H:%M:%S')
        if 'masuk' in r.tipe_absen: 
            kehadiran_dict[r.user_id]['masuk_time'] = wib_str
            kehadiran_dict[r.user_id]['masuk_record'] = r
        elif 'pulang' in r.tipe_absen: 
            kehadiran_dict[r.user_id]['pulang_time'] = wib_str
            kehadiran_dict[r.user_id]['pulang_record'] = r
            
    detail_kehadiran = []
    for user in User.query.filter_by(is_approved=True, role='user').order_by(User.nama).all():
        data = kehadiran_dict.get(user.id, {})
        status = "Belum Absen"
        if data.get('masuk_record'): status = "Hadir"
        if data.get('pulang_record'): status = "Sudah Pulang"
        detail_kehadiran.append({
            'user': user, 'status': status,
            'jam_masuk': data.get('masuk_time', '-'), 'jam_pulang': data.get('pulang_time', '-'),
            'masuk_record': data.get('masuk_record'), 'pulang_record': data.get('pulang_record')
        })

    return render_template('admin/admin_dashboard.html', 
        statistik={'total_pegawai': total_pegawai, 'hadir_hari_ini': hadir_count, 'tidak_hadir_hari_ini': total_pegawai - hadir_count, 'terlambat_hari_ini': terlambat},
        detail_kehadiran=detail_kehadiran, pending_users=User.query.filter_by(is_approved=False, role='user').all(), active_users=User.query.filter_by(is_approved=True, role='user').all(), now=now_wib)

@admin_bp.route('/manage_users')
@admin_required
def manage_users():
    return render_template('admin/admin_manage_users.html', 
        pending_users=User.query.filter_by(is_approved=False, role='user').order_by(User.id.desc()).all(),
        active_users=User.query.filter_by(is_approved=True, role='user').order_by(User.nama).all())

@admin_bp.route('/approve_user/<int:user_id>', methods=['POST'])
@admin_required
def approve_user(user_id):
    user = User.query.get_or_404(user_id)
    user.is_approved = True
    db.session.commit()
    flash(f'{user.nama} disetujui.', 'success')
    return redirect(url_for('admin.dashboard'))

@admin_bp.route('/delete_user/<int:user_id>', methods=['POST'])
@admin_required
def delete_user(user_id):
    user = User.query.get_or_404(user_id)
    try:
        if user.foto_profil and 'default' not in user.foto_profil: delete_from_local(user.foto_profil)
        for r in AttendanceRecord.query.filter_by(user_id=user_id).all():
            delete_from_local(r.foto_absen)
            db.session.delete(r)
        PhotoRecognition.query.filter_by(user_id=user_id).delete()
        db.session.delete(user)
        db.session.commit()
        flash('User dihapus.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Gagal hapus: {e}', 'danger')
    return redirect(url_for('admin.dashboard'))

@admin_bp.route('/add_user', methods=['GET', 'POST'])
@admin_required
def add_user():
    if request.method == 'POST':
        nip = request.form['nip']
        if User.query.filter_by(nip=nip).first():
            flash('NIP sudah ada.', 'danger')
        else:
            user = User(nama=request.form['nama'], nip=nip, jabatan=request.form['jabatan'], role=request.form['role'], is_approved=True)
            user.set_password(request.form['password'])
            db.session.add(user)
            db.session.commit()
            flash('User ditambahkan.', 'success')
            return redirect(url_for('admin.dashboard'))
    return render_template('admin/admin_add_user.html')

@admin_bp.route('/edit_user/<int:user_id>', methods=['GET', 'POST'])
@admin_required
def edit_user(user_id):
    user = User.query.get_or_404(user_id)
    if request.method == 'POST':
        user.nama = request.form['nama']
        user.nip = request.form['nip']
        user.jabatan = request.form['jabatan']
        user.role = request.form['role']
        user.status_kepegawaian = request.form.get('status_kepegawaian', 'Aktif')
        user.is_approved = request.form.get('is_approved') == 'on'
        db.session.commit()
        flash('Data diupdate.', 'success')
        return redirect(url_for('admin.dashboard'))
    return render_template('admin/admin_edit_user.html', user=user)

@admin_bp.route('/rekap_kehadiran')
@admin_required
def rekap_kehadiran():
    periode = request.args.get('periode', 'bulanan')
    today = datetime.now(tz_wib).date()
    start_date, end_date = today, today
    
    if periode == 'bulanan':
        start_date = today.replace(day=1)
        _, last = monthrange(today.year, today.month)
        end_date = today.replace(day=last)
    elif periode == 'mingguan':
        start_date = today - timedelta(days=today.weekday())
        end_date = start_date + timedelta(days=6)
    elif periode == 'manual':
        start_date = date.fromisoformat(request.args.get('tanggal_mulai', today.isoformat()))
        end_date = date.fromisoformat(request.args.get('tanggal_akhir', today.isoformat()))
        
    start_utc = tz_wib.localize(datetime.combine(start_date, time.min)).astimezone(pytz.utc)
    end_utc = tz_wib.localize(datetime.combine(end_date, time.max)).astimezone(pytz.utc)
    
    rekap_data = []
    total_kerja = sum(1 for d in range((end_date - start_date).days + 1) if (start_date + timedelta(days=d)).weekday() < 5)
    
    for user in User.query.filter_by(role='user').all():
        hadir = AttendanceRecord.query.filter(AttendanceRecord.user_id == user.id, AttendanceRecord.timestamp.between(start_utc, end_utc), AttendanceRecord.tipe_absen.contains('masuk')).count()
        rekap_data.append({'nama': user.nama, 'nip': user.nip, 'hadir': hadir, 'alpa': total_kerja - hadir, 'persentase': round((hadir/total_kerja*100) if total_kerja else 0, 2)})
        
    return render_template('admin/admin_rekap_kehadiran.html', rekap_data=rekap_data, periode=periode, tanggal_mulai=start_date.isoformat(), tanggal_akhir=end_date.isoformat())

@admin_bp.route('/export_excel')
@admin_required
def export_excel():
    # Ambil parameter filter (sama seperti rekap)
    periode = request.args.get('periode', 'bulanan')
    today = datetime.now(tz_wib).date()
    start_date, end_date = today, today
    
    if periode == 'bulanan':
        start_date = today.replace(day=1)
        _, last = monthrange(today.year, today.month)
        end_date = today.replace(day=last)
    elif periode == 'mingguan':
        start_date = today - timedelta(days=today.weekday())
        end_date = start_date + timedelta(days=6)
    elif periode == 'manual':
        start_date = date.fromisoformat(request.args.get('tanggal_mulai', today.isoformat()))
        end_date = date.fromisoformat(request.args.get('tanggal_akhir', today.isoformat()))

    start_utc = tz_wib.localize(datetime.combine(start_date, time.min)).astimezone(pytz.utc)
    end_utc = tz_wib.localize(datetime.combine(end_date, time.max)).astimezone(pytz.utc)
    total_kerja = sum(1 for d in range((end_date - start_date).days + 1) if (start_date + timedelta(days=d)).weekday() < 5)

    wb = Workbook()
    ws = wb.active
    ws.title = "Rekap Kehadiran"
    ws.append(["Nama Pegawai", "NIP", "Jumlah Hadir", "Jumlah Alpa", "Persentase Kehadiran (%)"])
    
    # Styling Header
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal='center')

    for user in User.query.filter_by(role='user').all():
        hadir = AttendanceRecord.query.filter(
            AttendanceRecord.user_id == user.id, 
            AttendanceRecord.timestamp.between(start_utc, end_utc), 
            AttendanceRecord.tipe_absen.contains('masuk')
        ).count()
        persentase = (hadir / total_kerja * 100) if total_kerja > 0 else 0
        ws.append([user.nama, user.nip, hadir, total_kerja - hadir, round(persentase, 2)])

    # Auto-adjust column width
    for col in ws.columns:
        max_length = 0
        column = col[0].column_letter
        for cell in col:
            try:
                if len(str(cell.value)) > max_length: max_length = len(str(cell.value))
            except: pass
        ws.column_dimensions[column].width = max_length + 2

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return send_file(
        out, 
        as_attachment=True, 
        download_name=f'rekap_kehadiran_{start_date}_{end_date}.xlsx', 
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )

@admin_bp.route('/manage_photos', methods=['GET', 'POST'])
@admin_required
def manage_photos():
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add_category':
            cat_name = request.form.get('category_name')
            if cat_name:
                db.session.add(Category(name=cat_name))
                flash('Kategori ditambahkan', 'success')
        elif action == 'upload_photo':
            file = request.files.get('photo')
            if file and file.filename != '':
                filename = secure_filename(file.filename)
                unique_name = f"admin_{session['user_id']}_{datetime.utcnow().strftime('%Y%m%d%H%M%S')}_{filename}"
                path = upload_to_local(file, 'gallery', unique_name)
                
                if path:
                    p = EventPhoto(
                        filename=path, 
                        caption=request.form.get('caption'), 
                        category_id=request.form.get('category_id') or None, 
                        uploader_user_id=session['user_id']
                    )
                    db.session.add(p)
                    db.session.commit()
                    
                    # Run AI Recognition
                    faces = recognize_faces_in_photo_local(path)
                    for f in faces:
                        u = User.query.filter_by(nip=f['nip']).first()
                        if u: 
                            db.session.add(PhotoRecognition(photo_id=p.id, user_id=u.id, face_box=json.dumps(f['box'])))
                    flash(f'Foto diunggah. {len(faces)} wajah dikenali.', 'success')
        db.session.commit()
        return redirect(url_for('admin.manage_photos'))
    
    return render_template('admin/admin_manage_photos.html', 
                           photos=EventPhoto.query.order_by(EventPhoto.created_at.desc()).all(), 
                           categories=Category.query.all())

@admin_bp.route('/pending_approval')
@admin_required
def pending_approval():
    # Grouping logic agar template admin_pending_approval.html tidak error
    pending_recognitions = PhotoRecognition.query.filter_by(status='pending').options(db.joinedload(PhotoRecognition.photo)).all()
    grouped_data = {}
    for rec in pending_recognitions:
        if rec.photo not in grouped_data: grouped_data[rec.photo] = []
        grouped_data[rec.photo].append(rec)
    
    # Sort by date descending
    sorted_grouped_data = sorted(grouped_data.items(), key=lambda x: x[0].created_at, reverse=True)
    
    return render_template('admin/admin_pending_approval.html', 
                           sorted_grouped_data=sorted_grouped_data, 
                           all_users=User.query.filter_by(role='user', is_approved=True).all())

@admin_bp.route('/batch_process_recognitions/<int:photo_id>', methods=['POST'])
@admin_required
def batch_process_recognitions(photo_id):
    photo = EventPhoto.query.get_or_404(photo_id)
    recognitions = PhotoRecognition.query.filter_by(photo_id=photo_id, status='pending').all()
    
    approved_count = 0
    rejected_count = 0
    
    try:
        for rec in recognitions:
            is_rejected = request.form.get(f'reject_{rec.id}') == 'on'
            if is_rejected:
                rec.status = 'rejected'
                rejected_count += 1
            else:
                user_id = request.form.get(f'user_id_{rec.id}')
                tipe_absen = request.form.get(f'tipe_absen_{rec.id}')
                
                if user_id and tipe_absen:
                    # Buat record absensi
                    new_record = AttendanceRecord(
                        user_id=user_id,
                        tipe_absen=tipe_absen,
                        timestamp=photo.created_at, # Gunakan waktu foto
                        foto_absen=photo.filename,
                        keterangan=f"Auto-tag dari Galeri: {photo.caption or 'Foto'}"
                    )
                    db.session.add(new_record)
                    rec.status = 'approved'
                    rec.approved_as = tipe_absen
                    rec.user_id = user_id
                    approved_count += 1
        
        db.session.commit()
        flash(f'Proses selesai: {approved_count} disetujui, {rejected_count} ditolak.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Gagal memproses: {str(e)}', 'danger')
        
    return redirect(url_for('admin.pending_approval'))

@admin_bp.route('/settings', methods=['GET', 'POST'])
@admin_required
def settings():
    if request.method == 'POST':
        form_keys = {
            'latitude': 'office_latitude',
            'longitude': 'office_longitude',
            'radius': 'allowed_radius_meters',
            'awal_masuk': 'batas_awal_masuk',
            'akhir_masuk': 'batas_akhir_masuk',
            'awal_pulang': 'batas_awal_pulang',
            'akhir_pulang': 'batas_akhir_pulang',
            'terlambat': 'batas_waktu_terlambat'
        }
        
        for form_name, db_key in form_keys.items():
            val = request.form.get(form_name)
            if val:
                s = Setting.query.filter_by(setting_key=db_key).first()
                if s: s.setting_value = val
                else: db.session.add(Setting(setting_key=db_key, setting_value=val))
        
        # Upload Logo
        file = request.files.get('app_logo')
        if file and file.filename != '':
            filename = secure_filename(file.filename)
            unique_name = f"logo_{datetime.utcnow().strftime('%Y%m%d%H%M%S')}_{filename}"
            path = upload_to_local(file, 'logos', unique_name)
            if path:
                s = Setting.query.filter_by(setting_key='app_logo').first()
                if s: 
                    # Hapus logo lama jika bukan default
                    if 'default' not in s.setting_value: delete_from_local(s.setting_value)
                    s.setting_value = path
                else: db.session.add(Setting(setting_key='app_logo', setting_value=path))

        db.session.commit()
        flash('Pengaturan diperbarui.', 'success')
        
    settings_dict = {s.setting_key: s.setting_value for s in Setting.query.all()}
    return render_template('admin/admin_settings.html', settings=settings_dict)

@admin_bp.route('/get-face-crop/<int:rec_id>')
@admin_required
def get_face_crop(rec_id):
    try:
        rec = PhotoRecognition.query.get_or_404(rec_id)
        if not rec.face_box or not rec.photo: raise ValueError("Data tidak lengkap")
        
        box = json.loads(rec.face_box)
        x, y, w, h = box['x'], box['y'], box['w'], box['h']
        
        # Logic crop image
        absolute_path = os.path.join(current_app.config['BASE_UPLOAD_FOLDER'], '..', rec.photo.filename) # Adjust path if needed
        # Fallback path fix
        if not os.path.exists(absolute_path):
             absolute_path = os.path.join(current_app.root_path, 'static', rec.photo.filename)
        
        img = Image.open(absolute_path)
        padding = 10
        img_cropped = img.crop((max(0, x-padding), max(0, y-padding), x+w+padding, y+h+padding))
        
        img_io = io.BytesIO()
        img_cropped.save(img_io, 'JPEG')
        img_io.seek(0)
        return send_file(img_io, mimetype='image/jpeg')
    except Exception as e:
        # Return blank image or error
        return redirect(url_for('static', filename='uploads_local/logos/logo-kominfo.png'))

# --- Tambahkan ini di app/routes/admin.py ---

@admin_bp.route('/delete_category/<int:category_id>', methods=['POST'])
def delete_category(category_id):
    # 1. Cari kategori berdasarkan ID
    category = Category.query.get_or_404(category_id)
    
    try:
        # 2. Hapus dari database
        db.session.delete(category)
        db.session.commit()
        flash('Kategori berhasil dihapus.', 'success')
    except Exception as e:
        # 3. Handle error (misal: kategori masih dipakai oleh foto)
        db.session.rollback()
        flash('Gagal menghapus kategori. Pastikan kategori tidak sedang digunakan oleh foto.', 'danger')
        print(f"Error delete category: {e}")

    # 4. Kembali ke halaman manajemen foto
    return redirect(url_for('admin.manage_photos'))

# Pastikan import ini ada di bagian paling atas file
import json
from flask import current_app # Ganti app.logger jadi current_app.logger

# --- Perbaikan Route ---
@admin_bp.route('/recheck_photos', methods=['POST'])
# @admin_required  <-- Uncomment jika Anda menggunakan decorator ini
def recheck_photos():  # Nama fungsi disederhanakan agar sesuai panggilan HTML
    try:
        all_photos = EventPhoto.query.all()
        total_new_recognitions = 0
        
        for photo in all_photos:
            # Hapus data pengenalan lama untuk foto ini
            PhotoRecognition.query.filter_by(photo_id=photo.id).delete()
            
            # Lakukan deteksi ulang
            # Pastikan fungsi recognize_faces_in_photo_local sudah di-import
            recognized_faces = recognize_faces_in_photo_local(photo.filename)
            
            if recognized_faces:
                for face_data in recognized_faces:
                    nip = face_data['nip']
                    box = face_data['box'] 
                    
                    user = User.query.filter_by(nip=nip).first()
                    
                    if user:
                        new_recognition = PhotoRecognition(
                            photo_id=photo.id, 
                            user_id=user.id,
                            face_box=json.dumps(box) 
                        )
                        db.session.add(new_recognition)
                
                total_new_recognitions += len(recognized_faces)
        
        db.session.commit()
        flash(f'Pengecekan ulang selesai. {total_new_recognitions} wajah berhasil dikenali ulang.', 'success')
        
    except Exception as e:
        db.session.rollback()
        # Gunakan current_app untuk logging di dalam blueprint
        current_app.logger.error(f"Gagal memproses pengecekan ulang: {str(e)}")
        flash(f'Gagal memproses pengecekan ulang: {str(e)}', 'danger')
        
    # Pastikan nama fungsi tujuan redirect benar (biasanya admin.manage_photos)
    return redirect(url_for('admin.manage_photos'))

@admin_bp.route('/edit_photo/<int:photo_id>', methods=['GET', 'POST'])
def edit_photo(photo_id):
    # 1. Ambil data foto berdasarkan ID, atau tampilkan 404 jika tidak ada
    photo = EventPhoto.query.get_or_404(photo_id)
    
    # 2. Ambil semua kategori untuk dropdown
    categories = Category.query.all()

    # 3. Jika form dikirim (tombol Simpan ditekan)
    if request.method == 'POST':
        photo.caption = request.form.get('caption')
        
        # Handle update kategori
        category_id = request.form.get('category_id')
        if category_id:
            photo.category_id = int(category_id)
        else:
            photo.category_id = None # Set null jika memilih "Tanpa Kategori"

        try:
            db.session.commit()
            flash('Informasi foto berhasil diperbarui.', 'success')
            return redirect(url_for('admin.manage_photos'))
        except Exception as e:
            db.session.rollback()
            flash('Gagal memperbarui foto.', 'danger')
            print(f"Error edit photo: {e}")

    # 4. Jika GET request, tampilkan halaman edit
    return render_template('admin/admin_edit_photo.html', photo=photo, categories=categories)

# --- Tambahkan Route Delete Photo ---
@admin_bp.route('/delete_photo/<int:photo_id>', methods=['POST'])
def delete_photo(photo_id):
    # 1. Cari foto di database
    photo = EventPhoto.query.get_or_404(photo_id)
    
    try:
        # 2. (Opsional) Hapus file fisik dari folder static jika ada
        # Pastikan path ini sesuai dengan struktur folder kamu
        if photo.filename:
            file_path = os.path.join(current_app.root_path, 'static', photo.filename)
            if os.path.exists(file_path):
                os.remove(file_path)

        # 3. Hapus data dari database
        # Note: Jika ada relasi cascade delete dengan PhotoRecognition, 
        # data pengenalan wajah juga akan ikut terhapus otomatis.
        db.session.delete(photo)
        db.session.commit()
        
        flash('Foto berhasil dihapus.', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash('Gagal menghapus foto.', 'danger')
        # Gunakan print atau logger untuk debug
        print(f"Error deleting photo: {e}")

    # 4. Kembali ke halaman manajemen foto
    return redirect(url_for('admin.manage_photos'))