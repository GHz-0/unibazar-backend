# UniBazar · Backend (Flask)

API REST `/api/v1` para la app Android + panel web de administración `/admin`. Base de datos en TiDB Cloud, imágenes en Cloudinary, despliegue en Render.

## 1. Base de datos (TiDB Cloud)
1. En tu clúster Starter abre **Connect** y elige el endpoint público. Anota **host, puerto (4000), usuario (termina en `.root`) y contraseña**.
2. Abre el **SQL Editor** del clúster, pega todo `schema.sql` y ejecútalo. Crea la BD `unibazar`, las 12 tablas, 5 categorías y 3 puntos de entrega.

## 2. Probar en tu computadora
```
python -m venv venv
venv\Scripts\activate          (Windows)   |   source venv/bin/activate   (Mac/Linux)
pip install -r requirements.txt
copy .env.example .env         (Windows)   |   cp .env.example .env
```
Llena `.env` (DB_*, CLOUDINARY_URL, y dos cadenas largas distintas en JWT_SECRET y SECRET_KEY; en pruebas locales deja COOKIE_SECURE=0). Luego:
```
python crear_admin.py tu_correo@tuxtla.tecnm.mx "Tu Nombre"     (te pide la contraseña)
flask --app app run
```
Abre http://127.0.0.1:5000/admin/login y entra con ese administrador. Revisa http://127.0.0.1:5000/health.

Pruebas rápidas de la API (otra terminal):
```
curl -X POST http://127.0.0.1:5000/api/v1/auth/registro -H "Content-Type: application/json" -d "{\"nombre\":\"Prueba\",\"correo\":\"prueba@tuxtla.tecnm.mx\",\"contrasena\":\"Prueba1234\"}"
curl http://127.0.0.1:5000/api/v1/categorias
```

## 3. Subir a GitHub
Repositorio privado con esta carpeta (el `.gitignore` ya excluye `.env`). **Nunca subas `.env`.**

## 4. Render (plan Free)
New + > **Web Service** > conecta el repositorio.
- Runtime: Python 3 · Build Command: `pip install -r requirements.txt` · Start Command: `gunicorn app:app`
- Instance type: **Free**
- Environment: `PYTHON_VERSION=3.12.7`, `DB_HOST`, `DB_PORT=4000`, `DB_USER`, `DB_PASSWORD`, `DB_NAME=unibazar`, `JWT_SECRET`, `SECRET_KEY`, `COOKIE_SECURE=1`, `CLOUDINARY_URL`, `PUBLIC_URL=https://TU-SERVICIO.onrender.com`
- Opcionales para el correo de recuperación: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`. Sin ellos, el enlace aparece en los Logs de Render.
- Crea el administrador de producción ejecutando `python crear_admin.py ...` desde tu computadora con el `.env` apuntando a TiDB (es la misma base).

Render Free se duerme tras 15 min sin tráfico; la primera petición tarda cerca de 1 minuto. Antes de una demostración abre `https://TU-SERVICIO.onrender.com/health`.

## 5. Conectar la app Android
En `app/build.gradle.kts`: `USE_MOCK` a `false` y `BASE_URL` a `https://TU-SERVICIO.onrender.com/api/v1/` (con `/` al final). Sync y ejecuta.

## Notas de diseño
- Un pedido con artículos de varios vendedores se divide en **un pedido por vendedor**.
- El stock se reserva al crear el pedido y se libera al rechazar o al devolver una renta.
- Publicaciones nuevas quedan `en_revision` hasta que un administrador las aprueba; si se rechazan quedan `rechazada` y, al editarlas, vuelven a revisión.
- Tras 5 intentos fallidos de inicio de sesión la cuenta se bloquea 15 minutos. Las sesiones del panel expiran a los 30 minutos de inactividad.
- "Categorías más buscadas" del panel se muestra como "categorías con más publicaciones" (no se registran búsquedas).
- Las notificaciones push (`notify()` en `app.py`) solo se registran en logs hasta integrar Firebase.
- Cambios respecto al diccionario de datos: `pedidos.id_vendedor`, `pedidos.motivo_rechazo`, `usuarios.intentos_fallidos`, `usuarios.bloqueado_hasta` y el estado `rechazada` en publicaciones.
