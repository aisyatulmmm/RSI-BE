# RSI Gunungkidul Admin

## Menyiapkan database MySQL melalui phpMyAdmin

1. Jalankan Apache dan MySQL dari XAMPP, lalu buka <http://localhost/phpmyadmin/>.
2. Buat database bernama `db_backendRSIWeb` dengan collation `utf8mb4_unicode_ci`.
3. Pilih database `db_backendRSIWeb`, buka tab **Import**, pilih file `db_backendRSIWeb.sql`, lalu tekan **Import/Go**.
4. Buat file `.env` di folder proyek, lalu isi dan sesuaikan dengan konfigurasi MySQL lokal:

   ```dotenv
   RSI_DB_HOST=127.0.0.1
   RSI_DB_PORT=3306
   RSI_DB_USER=root
   RSI_DB_PASSWORD=
   RSI_DB_NAME=db_backendRSIWeb
   RSI_PORT=8000
   ```

   Jangan commit file `.env` karena dapat berisi kredensial.
5. Untuk menjalankan tanpa virtual environment, pasang dependency ke Python global:

   ```powershell
   py -3 -m pip install -r requirements.txt
   ```

6. Jalankan server:

   ```powershell
   py -3 server.py
   ```

   Browser akan terbuka otomatis ke halaman login di <http://127.0.0.1:8000/>. Jika browser tidak terbuka, buka alamat tersebut manual. Server memastikan tabel tersedia; data dokter dimuat dari database dan ditambahkan melalui form di web.

Jika MySQL memakai password, isi `RSI_DB_PASSWORD` di `.env` sesuai password lokal. Nilai environment yang sudah disetel di terminal akan mengesampingkan nilai dari `.env`.

Artikel, dokter, jadwal, reels, dan promo tersimpan di MySQL. Video reels menerima MP4/WebM hingga 16 MB dan banner promo dibatasi 8 MB setelah diproses. Bila upload video besar ditolak MySQL, sesuaikan `max_allowed_packet` MySQL menjadi minimal `32M`.

## Menambahkan akun login

1. Pastikan `RSI_DB_NAME` di `.env` berisi `db_backendRSIWeb`, lalu jalankan `py -3 add_user.py`.
2. Masukkan username baru dan password saat diminta. Tidak ada batas minimal panjang password, tetapi password tidak boleh kosong. Password tidak ditampilkan dan langsung disimpan sebagai hash PBKDF2.
3. Login ke web menggunakan akun tersebut.

Tabel `users` dan `user_sessions` dibuat otomatis ketika server dijalankan. Login web menggunakan akun aktif di tabel `users`.
