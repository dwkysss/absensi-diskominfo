from flask import Blueprint, render_template, request, redirect, url_for, flash, session, send_file
from app.extensions import db
from app.models import User
from app.helpers import login_required, generate_captcha_text
from PIL import Image, ImageDraw, ImageFont
import io
import random

auth_bp = Blueprint('auth', __name__)

@auth_bp.route('/')
def index():
    return redirect(url_for('auth.login'))

@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if 'user_id' in session:
        return redirect(url_for('user.dashboard'))
    if request.method == 'POST':
        nip = request.form.get('nip')
        password = request.form.get('password')
        user_captcha = request.form.get('captcha')
        correct_captcha = session.pop('captcha_answer', None)
        
        if not correct_captcha or user_captcha.lower() != correct_captcha.lower():
            return render_template('login.html', captcha_error="Kode CAPTCHA salah.")
        if not nip or not password:
            flash('NIP dan Password harus diisi.', 'warning')
            return redirect(url_for('auth.login'))
            
        user = User.query.filter_by(nip=nip).first()
        if user and user.check_password(password):
            if not user.is_active:
                if not user.is_approved: flash('Akun belum disetujui Admin.', 'warning')
                elif user.status_kepegawaian != 'Aktif': flash('Status kepegawaian tidak aktif.', 'warning')
                return redirect(url_for('auth.login'))
            
            session['user_id'] = user.id
            session['nama'] = user.nama
            session['role'] = user.role
            flash('Login berhasil!', 'success')
            
            if not user.face_embedding: return redirect(url_for('user.setup_wajah'))
            if user.role == 'admin': return redirect(url_for('admin.dashboard'))
            else: return redirect(url_for('user.dashboard'))
            
        flash('Login gagal. Periksa NIP dan password.', 'danger')
        return redirect(url_for('auth.login'))
    return render_template('login.html')

@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        nama = request.form['nama']
        nip = request.form['nip']
        password = request.form['password']
        jabatan = request.form.get('jabatan')
        if User.query.filter_by(nip=nip).first():
            flash('NIP sudah terdaftar.', 'danger')
            return redirect(url_for('auth.register'))
        new_user = User(nama=nama, nip=nip, jabatan=jabatan, role='user')
        new_user.set_password(password)
        db.session.add(new_user)
        db.session.commit()
        flash('Registrasi berhasil. Menunggu persetujuan admin.', 'info')
        return redirect(url_for('auth.login'))
    return render_template('register.html')

@auth_bp.route('/logout')
@login_required
def logout():
    session.clear()
    flash('Anda telah logout.', 'info')
    return redirect(url_for('auth.login'))

@auth_bp.route('/captcha-image')
def captcha_image():
    captcha_text = generate_captcha_text()
    session['captcha_answer'] = captcha_text
    width, height = 150, 50
    img = Image.new('RGB', (width, height), color=(230, 230, 230))
    d = ImageDraw.Draw(img)
    try: font = ImageFont.load_default()
    except: font = None
    text_color = (random.randint(0, 100), random.randint(0, 100), random.randint(0, 100))
    d.text((width/2, height/2), captcha_text, fill=text_color, font=font, anchor="mm")
    img_io = io.BytesIO()
    img.save(img_io, 'PNG')
    img_io.seek(0)
    return send_file(img_io, mimetype='image/png')