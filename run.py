from app import create_app
import os

app = create_app()

if __name__ == '__main__':
    port = int(os.environ.get("PORT", 8080))
    debug = os.environ.get("FLASK_DEBUG", "false") == "true"
    print("\n=== APLIKASI ABSENSI MODULAR ===")
    print(f"Jalan di: http://127.0.0.1:{port}")
    app.run(host="0.0.0.0", port=port, debug=debug)