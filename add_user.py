from datetime import datetime, timezone
from getpass import getpass
import uuid

import server


EXPECTED_DATABASE_NAME = "db_backendRSIWeb"


def main():
    if server.DB_NAME.casefold() != EXPECTED_DATABASE_NAME.casefold():
        raise SystemExit(
            f"Database aktif adalah {server.DB_NAME!r}. "
            f"Atur RSI_DB_NAME ke {EXPECTED_DATABASE_NAME!r} terlebih dahulu."
        )

    username = input("Username baru: ").strip()
    if not server.USERNAME_PATTERN.fullmatch(username):
        raise SystemExit(
            "Username harus 3-64 karakter: huruf, angka, titik, garis bawah, atau tanda hubung."
        )

    password = getpass("Password: ")
    if not password:
        raise SystemExit("Password wajib diisi.")
    if password != getpass("Ulangi password: "):
        raise SystemExit("Password tidak sama.")

    server.initialize_database()
    created_at = datetime.now(timezone.utc).isoformat()
    user_id = f"user-{uuid.uuid4().hex}"
    password_hash = server.hash_password(password)

    try:
        with server.database() as connection:
            existing_user = connection.execute(
                "SELECT id FROM users WHERE username = ?",
                (username,),
            ).fetchone()
            if existing_user:
                raise SystemExit("Username tersebut sudah terdaftar.")
            connection.execute(
                """
                INSERT INTO users
                    (id, username, password_hash, is_active, created_at, updated_at)
                VALUES (?, ?, ?, 1, ?, ?)
                """,
                (user_id, username, password_hash, created_at, created_at),
            )
    except server.IntegrityError as error:
        if error.args and error.args[0] == 1062:
            raise SystemExit("Username tersebut sudah terdaftar.") from error
        raise

    print(f"Akun {username!r} berhasil disimpan ke {server.DB_NAME}.")


if __name__ == "__main__":
    main()
