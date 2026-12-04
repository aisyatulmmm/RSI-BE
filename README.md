# RSI Gunungkidul Admin

## Menyiapkan database MySQL melalui phpMyAdmin

1. Jalankan Apache dan MySQL dari XAMPP, lalu buka <http://localhost/phpmyadmin/>.
2. Buat database bernama `db_backendRSIWeb` dengan collation `utf8mb4_unicode_ci`.
3. Pilih database `db_backendRSIWeb`, buka tab **Import**, pilih file `db_backendRSIWeb.sql`, lalu tekan **Import/Go**.
4. Di terminal pada folder proyek, pasang dependency dengan `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`.
5. Atur kredensial MySQL pada terminal yang sama, lalu jalankan server:

   ```powershell
   $env:RSI_DB_HOST = "127.0.0.1"
   $env:RSI_DB_PORT = "3306"
   $env:RSI_DB_USER = "root"
   $env:RSI_DB_PASSWORD = ""
   $env:RSI_DB_NAME = "db_backendRSIWeb"
   .\.venv\Scripts\python.exe server.py
   ```

6. Browser akan terbuka otomatis ke halaman login di <http://127.0.0.1:8000/>. Jika browser tidak terbuka, buka alamat tersebut manual. Server memastikan tabel tersedia; data dokter dimuat dari database dan ditambahkan melalui form di web.

Jika MySQL memakai password, isi `RSI_DB_PASSWORD` sesuai password lokal. Variabel tersebut hanya berlaku di terminal tempat server dijalankan; jangan simpan password ke source code.

Artikel, dokter, jadwal, reels, dan promo tersimpan di MySQL. Video reels menerima MP4/WebM hingga 16 MB dan banner promo dibatasi 8 MB setelah diproses. Bila upload video besar ditolak MySQL, sesuaikan `max_allowed_packet` MySQL menjadi minimal `32M`.

## Menambahkan akun login

1. Di terminal project, pastikan `RSI_DB_NAME` berisi `db_backendRSIWeb`, lalu jalankan `.\.venv\Scripts\python.exe add_user.py`.
2. Masukkan username baru dan password saat diminta. Tidak ada batas minimal panjang password, tetapi password tidak boleh kosong. Password tidak ditampilkan dan langsung disimpan sebagai hash PBKDF2.
3. Login ke web menggunakan akun tersebut.

Tabel `users` dan `user_sessions` dibuat otomatis ketika server dijalankan. Login web menggunakan akun aktif di tabel `users`.
