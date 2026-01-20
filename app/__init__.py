from flask import Flask, url_for
from config import Config
from app.extensions import db
from app.helpers import format_to_wib
import os
import logging
from werkzeug.security import generate_password_hash

def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    # Inisialisasi DB
    db.init_app(app)

    # Setup Logging
    logging.basicConfig(level=logging.INFO)

    # Context Processor (Inject Logo ke semua template)
    from app.models import Setting
    @app.context_processor
    def inject_logo():
        logo_setting = Setting.query.filter_by(setting_key='app_logo').first()
        logo_path = logo_setting.setting_value if logo_setting else 'uploads_local/logos/logo-kominfo.png'
        return dict(app_logo=url_for('static', filename=logo_path))

    # Template Filter
    app.add_template_filter(format_to_wib, 'wib')

    with app.app_context():
        # Buat Folder Static jika belum ada
        for folder in ['profile_pics', 'gallery', 'attendance', 'logos']:
            os.makedirs(os.path.join(app.config['BASE_UPLOAD_FOLDER'], folder), exist_ok=True)
        os.makedirs('face_db', exist_ok=True)
        
        # Buat Tabel DB
        db.create_all()
        
        # Buat Admin Default
        from app.models import User, Setting
        if not User.query.filter_by(role='admin').first():
            admin = User(nama="Admin Utama", nip="admin", role='admin', is_approved=True)
            admin.set_password("admin123")
            db.session.add(admin)
            
            # Default Settings
            defaults = {
                'app_logo': 'uploads_local/logos/logo-kominfo.png',
                'office_latitude': '-6.9174', 'office_longitude': '107.6191',
                'allowed_radius_meters': '100', 'batas_waktu_terlambat': '08:30:00',
                'batas_awal_masuk': '07:00:00', 'batas_akhir_masuk': '10:00:00',
                'batas_awal_pulang': '15:00:00', 'batas_akhir_pulang': '23:59:00'
            }
            for k, v in defaults.items():
                if not Setting.query.filter_by(setting_key=k).first(): db.session.add(Setting(setting_key=k, setting_value=v))
            db.session.commit()
            print("Admin default dibuat: NIP=admin, PASS=admin123")

    # Registrasi Blueprints (Routes)
    from app.routes.auth import auth_bp
    from app.routes.user import user_bp
    from app.routes.admin import admin_bp
    
    app.register_blueprint(auth_bp)
    app.register_blueprint(user_bp)
    app.register_blueprint(admin_bp)

    return app