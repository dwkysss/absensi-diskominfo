from app.extensions import db
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime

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
    foto_profil = db.Column(db.String(255), default='uploads_local/logos/logo-kominfo.png') 
    status_kepegawaian = db.Column(db.String(50), nullable=False, default='Aktif')
    is_approved = db.Column(db.Boolean, nullable=False, default=False)
    has_completed_tour = db.Column(db.Boolean, nullable=False, default=False)

    @property
    def is_active(self):
        return self.is_approved and self.status_kepegawaian == 'Aktif'
    def set_password(self, password):
        self.password_hash = generate_password_hash(password)
    def check_password(self, password):
        return check_password_hash(self.password_hash, password)
    def __repr__(self):
        return f'<User {self.nama} (NIP: {self.nip})>'

class AttendanceRecord(db.Model):
    __tablename__ = 'attendance_records'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    tipe_absen = db.Column(db.String(50), nullable=False)
    timestamp = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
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

class PhotoRecognition(db.Model):
    __tablename__ = 'photo_recognitions'
    id = db.Column(db.Integer, primary_key=True)
    photo_id = db.Column(db.Integer, db.ForeignKey('event_photos.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    status = db.Column(db.String(20), nullable=False, default='pending')
    approved_as = db.Column(db.String(50), nullable=True)
    face_box = db.Column(db.String(100), nullable=True)
    user = db.relationship('User', backref='recognitions')
    photo = db.relationship('EventPhoto', backref='recognitions')