"""Crea (o actualiza) un administrador. Uso:  python crear_admin.py correo@tuxtla.tecnm.mx "Nombre" """
import getpass, sys
from app import app, ex, q, hash_pw, pass_ok

if len(sys.argv) < 3: sys.exit('Uso: python crear_admin.py correo "Nombre"')
correo, nombre = sys.argv[1].strip().lower(), sys.argv[2]
pw = getpass.getpass("Contraseña del administrador (mín. 8, letras y números): ")
if not pass_ok(pw): sys.exit("Contraseña no válida")
with app.app_context():
    if q("SELECT 1 FROM usuarios WHERE correo=%s", (correo,), one=True):
        ex("UPDATE usuarios SET rol='admin', contrasena_hash=%s, estado='activo' WHERE correo=%s", (hash_pw(pw), correo))
    else:
        ex("INSERT INTO usuarios (nombre,correo,contrasena_hash,rol) VALUES (%s,%s,%s,'admin')", (nombre, correo, hash_pw(pw)))
    print("Administrador listo:", correo)
