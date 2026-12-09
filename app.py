"""UniBazar · backend (API REST /api/v1 + panel web /admin). Flask + TiDB (MySQL) + Cloudinary."""
import os, re, json, csv, io, smtplib, logging
from datetime import datetime, date, timedelta
from decimal import Decimal
from email.message import EmailMessage
from functools import wraps

import bcrypt, certifi, jwt, pymysql, pymysql.cursors
import cloudinary, cloudinary.uploader
from dotenv import load_dotenv
from flask import (Flask, Response, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from flask.json.provider import DefaultJSONProvider

load_dotenv()
DOMINIO = "@tuxtla.tecnm.mx"
JWT_SECRET = os.getenv("JWT_SECRET", "dev-jwt-secret")
PAGE = 20
MAX_INTENTOS, BLOQUEO_MIN = 5, 15


class Provider(DefaultJSONProvider):
    @staticmethod
    def default(o):
        if isinstance(o, Decimal): return float(o)
        if isinstance(o, (datetime, date)): return o.isoformat()
        return DefaultJSONProvider.default(o)


app = Flask(__name__)
app.json = Provider(app)
app.secret_key = os.getenv("SECRET_KEY", "dev-secret")
app.config.update(MAX_CONTENT_LENGTH=25 * 1024 * 1024, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "0") == "1",
                  PERMANENT_SESSION_LIFETIME=timedelta(minutes=30))
cloudinary.config(secure=True)  # lee CLOUDINARY_URL del entorno
log = logging.getLogger("unibazar")


# ----------------------------- base de datos -----------------------------
def conn():
    if "db" not in g:
        g.db = pymysql.connect(
            host=os.getenv("DB_HOST"), port=int(os.getenv("DB_PORT", "4000")), user=os.getenv("DB_USER"),
            password=os.getenv("DB_PASSWORD"), database=os.getenv("DB_NAME", "unibazar"), charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor, autocommit=True, connect_timeout=30,
            ssl={"ca": certifi.where()})
    return g.db


@app.teardown_appcontext
def close_db(_):
    db = g.pop("db", None)
    if db is not None: db.close()


def q(sql, args=(), one=False):
    with conn().cursor() as c:
        c.execute(sql, args if args else None)
        return c.fetchone() if one else c.fetchall()


def ex(sql, args=()):
    with conn().cursor() as c:
        c.execute(sql, args if args else None)
        return c.lastrowid


def marks(n): return ",".join(["%s"] * n)


# ----------------------------- utilidades -----------------------------
def bad(texto, code=400): return jsonify({"mensaje": texto}), code


def pass_ok(p): return isinstance(p, str) and len(p) >= 8 and any(ch.isdigit() for ch in p) and any(ch.isalpha() for ch in p)
def hash_pw(p): return bcrypt.hashpw(p.encode(), bcrypt.gensalt()).decode()
def check_pw(p, h): return bcrypt.checkpw(p.encode(), h.encode())


def make_token(uid, minutes=60 * 24 * 7, purpose="auth"):
    return jwt.encode({"uid": uid, "purpose": purpose, "exp": datetime.utcnow() + timedelta(minutes=minutes)}, JWT_SECRET, algorithm="HS256")


def user_json(u, privado=True):
    return {"id": u["id_usuario"], "nombre": u["nombre"], "correo": u["correo"] if privado else "", "carrera": u["carrera"],
            "telefono": u["telefono"], "fotoUrl": u["foto_url"], "rol": u["rol"]}


def send_mail(to, asunto, cuerpo):
    host = os.getenv("SMTP_HOST")
    if not host:
        log.warning("SMTP no configurado. Correo para %s: %s", to, cuerpo); print("CORREO ->", to, cuerpo); return
    m = EmailMessage(); m["Subject"], m["From"], m["To"] = asunto, os.getenv("SMTP_FROM") or os.getenv("SMTP_USER"), to
    m.set_content(cuerpo)
    with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=20) as s:
        s.starttls(); s.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD")); s.send_message(m)


def notify(id_usuario, titulo, cuerpo):
    """Aquí se enviará la notificación push con Firebase (FCM). Por ahora solo se registra en logs."""
    log.info("PUSH usuario %s: %s - %s", id_usuario, titulo, cuerpo)


def token_required(f):
    @wraps(f)
    def w(*a, **k):
        h = request.headers.get("Authorization", "")
        if not h.startswith("Bearer "): return bad("Sesión requerida", 401)
        try:
            d = jwt.decode(h[7:], JWT_SECRET, algorithms=["HS256"])
            if d.get("purpose") != "auth": return bad("Token inválido", 401)
        except jwt.PyJWTError:
            return bad("Sesión vencida", 401)
        u = q("SELECT * FROM usuarios WHERE id_usuario=%s", (d["uid"],), one=True)
        if not u or u["estado"] != "activo": return bad("Cuenta no disponible", 403)
        g.user = u
        return f(*a, **k)
    return w


def intentar_login(correo, password):
    """Devuelve (usuario, error). Bloquea 15 min tras 5 intentos fallidos."""
    u = q("SELECT * FROM usuarios WHERE correo=%s", (correo.strip().lower(),), one=True)
    if not u: return None, ("Credenciales incorrectas", 401)
    if u["bloqueado_hasta"] and u["bloqueado_hasta"] > datetime.now():
        return None, ("Demasiados intentos. Espera 15 minutos", 429)
    if not check_pw(password, u["contrasena_hash"]):
        n = u["intentos_fallidos"] + 1
        if n >= MAX_INTENTOS:
            ex("UPDATE usuarios SET intentos_fallidos=0, bloqueado_hasta=%s WHERE id_usuario=%s", (datetime.now() + timedelta(minutes=BLOQUEO_MIN), u["id_usuario"]))
        else:
            ex("UPDATE usuarios SET intentos_fallidos=%s WHERE id_usuario=%s", (n, u["id_usuario"]))
        return None, ("Credenciales incorrectas", 401)
    if u["estado"] != "activo": return None, ("Cuenta bloqueada", 403)
    ex("UPDATE usuarios SET intentos_fallidos=0, bloqueado_hasta=NULL WHERE id_usuario=%s", (u["id_usuario"],))
    return u, None


# ----------------------------- serializadores -----------------------------
PUB_SQL = """SELECT p.*, c.nombre AS categoria, u.nombre AS vendedor FROM publicaciones p
             JOIN categorias c ON c.id_categoria=p.id_categoria JOIN usuarios u ON u.id_usuario=p.id_vendedor"""


def pubs_json(rows):
    if not rows: return []
    ids = [r["id_publicacion"] for r in rows]
    imgs = {}
    for im in q(f"SELECT id_publicacion, url FROM imagenes_publicacion WHERE id_publicacion IN ({marks(len(ids))}) ORDER BY orden", ids):
        imgs.setdefault(im["id_publicacion"], []).append(im["url"])
    return [{"id": r["id_publicacion"], "idVendedor": r["id_vendedor"], "vendedor": r["vendedor"], "idCategoria": r["id_categoria"],
             "categoria": r["categoria"], "titulo": r["titulo"], "descripcion": r["descripcion"], "precio": r["precio"],
             "estadoFisico": r["estado_fisico"], "tipoOperacion": r["tipo_operacion"], "stock": r["stock"], "estado": r["estado"],
             "imagenes": imgs.get(r["id_publicacion"], [])} for r in rows]


def pedidos_json(where, args):
    rows = q(f"""SELECT p.*, pe.nombre AS punto, c.nombre AS comprador, v.nombre AS vendedor,
                 EXISTS(SELECT 1 FROM calificaciones k WHERE k.id_pedido=p.id_pedido) AS calificado
                 FROM pedidos p JOIN puntos_entrega pe ON pe.id_punto=p.id_punto JOIN usuarios c ON c.id_usuario=p.id_comprador
                 JOIN usuarios v ON v.id_usuario=p.id_vendedor WHERE {where} ORDER BY p.id_pedido DESC""", args)
    if not rows: return []
    ids = [r["id_pedido"] for r in rows]
    det = {}
    for d in q(f"""SELECT d.*, pu.titulo FROM detalle_pedido d JOIN publicaciones pu ON pu.id_publicacion=d.id_publicacion
                   WHERE d.id_pedido IN ({marks(len(ids))})""", ids):
        det.setdefault(d["id_pedido"], []).append({
            "idPublicacion": d["id_publicacion"], "titulo": d["titulo"], "cantidad": d["cantidad"], "precioUnitario": d["precio_unitario"],
            "fechaInicio": d["fecha_inicio_renta"].isoformat() if d["fecha_inicio_renta"] else None,
            "fechaFin": d["fecha_fin_renta"].isoformat() if d["fecha_fin_renta"] else None})
    return [{"id": r["id_pedido"], "estado": r["estado"], "total": r["total"], "punto": r["punto"], "fecha": r["fecha_pedido"].date().isoformat(),
             "comprador": r["comprador"], "vendedor": r["vendedor"], "items": det.get(r["id_pedido"], []), "calificado": bool(r["calificado"])} for r in rows]


# ----------------------------- API: autenticación -----------------------------
@app.get("/")
@app.get("/health")
def health(): return jsonify({"servicio": "UniBazar API", "estado": "ok"})


@app.post("/api/v1/auth/registro")
def registro():
    d = request.get_json(silent=True) or {}
    nombre, correo, pw = (d.get("nombre") or "").strip(), (d.get("correo") or "").strip().lower(), d.get("contrasena")
    if not nombre or not correo.endswith(DOMINIO): return bad("Usa tu correo institucional " + DOMINIO)
    if not pass_ok(pw): return bad("La contraseña necesita 8 caracteres, letras y números")
    if q("SELECT 1 FROM usuarios WHERE correo=%s", (correo,), one=True): return bad("Ese correo ya está registrado", 409)
    uid = ex("INSERT INTO usuarios (nombre, correo, contrasena_hash) VALUES (%s,%s,%s)", (nombre, correo, hash_pw(pw)))
    u = q("SELECT * FROM usuarios WHERE id_usuario=%s", (uid,), one=True)
    return jsonify({"token": make_token(uid), "usuario": user_json(u)}), 201


@app.post("/api/v1/auth/login")
def login():
    d = request.get_json(silent=True) or {}
    u, err = intentar_login(d.get("correo") or "", d.get("contrasena") or "")
    if err: return bad(*err)
    return jsonify({"token": make_token(u["id_usuario"]), "usuario": user_json(u)})


@app.post("/api/v1/auth/recuperar")
def recuperar():
    correo = ((request.get_json(silent=True) or {}).get("correo") or "").strip().lower()
    u = q("SELECT * FROM usuarios WHERE correo=%s", (correo,), one=True)
    if u:
        link = f"{os.getenv('PUBLIC_URL', request.host_url.rstrip('/'))}/restablecer?token={make_token(u['id_usuario'], 30, 'reset')}"
        try: send_mail(correo, "Restablecer tu contraseña de UniBazar", f"Entra a este enlace (vence en 30 minutos):\n{link}")
        except Exception as e: log.error("No se pudo enviar el correo: %s", e)
    return jsonify({"mensaje": "Si el correo existe, te enviamos un enlace para restablecer tu contraseña"})


@app.route("/restablecer", methods=["GET", "POST"])
def restablecer():
    tok = request.values.get("token", "")
    try: d = jwt.decode(tok, JWT_SECRET, algorithms=["HS256"]); assert d["purpose"] == "reset"
    except Exception: return render_template("restablecer.html", error="El enlace no es válido o ya venció", ok=False, token=""), 400
    if request.method == "POST":
        if not pass_ok(request.form.get("password")): return render_template("restablecer.html", error="Mínimo 8 caracteres, con letras y números", ok=False, token=tok)
        ex("UPDATE usuarios SET contrasena_hash=%s, intentos_fallidos=0, bloqueado_hasta=NULL WHERE id_usuario=%s", (hash_pw(request.form["password"]), d["uid"]))
        return render_template("restablecer.html", error=None, ok=True, token="")
    return render_template("restablecer.html", error=None, ok=False, token=tok)


# ----------------------------- API: catálogo -----------------------------
@app.get("/api/v1/categorias")
def categorias():
    return jsonify([{"id": r["id_categoria"], "nombre": r["nombre"]} for r in q("SELECT * FROM categorias WHERE activa=1 ORDER BY nombre")])


@app.get("/api/v1/puntos-entrega")
def puntos():
    return jsonify([{"id": r["id_punto"], "nombre": r["nombre"], "referencia": r["referencia"], "horario": r["horario"]}
                    for r in q("SELECT * FROM puntos_entrega WHERE activo=1 ORDER BY nombre")])


@app.get("/api/v1/publicaciones")
def publicaciones():
    w, a = ["p.estado='activa'", "p.stock>0", "u.estado='activo'"], []
    if request.args.get("q"): w.append("p.titulo LIKE %s"); a.append("%" + request.args["q"].strip() + "%")
    if request.args.get("categoria", type=int): w.append("p.id_categoria=%s"); a.append(request.args.get("categoria", type=int))
    if request.args.get("tipo") in ("venta", "renta"): w.append("p.tipo_operacion=%s"); a.append(request.args["tipo"])
    if request.args.get("precioMax", type=float): w.append("p.precio<=%s"); a.append(request.args.get("precioMax", type=float))
    page = max(request.args.get("page", 1, type=int), 1)
    rows = q(f"{PUB_SQL} WHERE {' AND '.join(w)} ORDER BY p.id_publicacion DESC LIMIT %s OFFSET %s", a + [PAGE, (page - 1) * PAGE])
    return jsonify(pubs_json(rows))


@app.get("/api/v1/publicaciones/<int:pid>")
def publicacion(pid):
    r = q(f"{PUB_SQL} WHERE p.id_publicacion=%s AND p.estado<>'eliminada'", (pid,), one=True)
    return jsonify(pubs_json([r])[0]) if r else bad("Publicación no encontrada", 404)


def validar_pub(d):
    try:
        v = dict(titulo=str(d["titulo"]).strip(), descripcion=str(d["descripcion"]).strip(), idCategoria=int(d["idCategoria"]),
                 precio=float(d["precio"]), estadoFisico=d["estadoFisico"], tipoOperacion=d["tipoOperacion"], stock=int(d["stock"]))
    except (KeyError, ValueError, TypeError): return None, "Datos incompletos o inválidos"
    if not v["titulo"] or len(v["titulo"]) > 100 or not v["descripcion"]: return None, "Título o descripción inválidos"
    if v["precio"] <= 0 or v["stock"] < 1: return None, "Precio o piezas inválidos"
    if v["estadoFisico"] not in ("nuevo", "como nuevo", "usado") or v["tipoOperacion"] not in ("venta", "renta"): return None, "Estado u operación inválidos"
    if not q("SELECT 1 FROM categorias WHERE id_categoria=%s AND activa=1", (v["idCategoria"],), one=True): return None, "Categoría no válida"
    return v, None


@app.post("/api/v1/publicaciones")
@token_required
def publicar():
    try: d = json.loads(request.form.get("datos", "{}"))
    except ValueError: return bad("Datos inválidos")
    v, err = validar_pub(d)
    if err: return bad(err)
    fotos = [f for f in request.files.getlist("fotos") if f and f.filename][:5]
    if not fotos: return bad("Agrega al menos una foto")
    urls = []
    try:
        for f in fotos: urls.append(cloudinary.uploader.upload(f.stream, folder="unibazar", resource_type="image")["secure_url"])
    except Exception as e:
        log.error("Cloudinary: %s", e); return bad("No se pudieron subir las fotos", 502)
    pid = ex("""INSERT INTO publicaciones (id_vendedor,id_categoria,titulo,descripcion,precio,estado_fisico,tipo_operacion,stock)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (g.user["id_usuario"], v["idCategoria"], v["titulo"], v["descripcion"], v["precio"], v["estadoFisico"], v["tipoOperacion"], v["stock"]))
    for i, u in enumerate(urls): ex("INSERT INTO imagenes_publicacion (id_publicacion,url,orden) VALUES (%s,%s,%s)", (pid, u, i))
    return jsonify(pubs_json([q(f"{PUB_SQL} WHERE p.id_publicacion=%s", (pid,), one=True)])[0]), 201


def propia(pid):
    p = q("SELECT * FROM publicaciones WHERE id_publicacion=%s AND estado<>'eliminada'", (pid,), one=True)
    return p if p and p["id_vendedor"] == g.user["id_usuario"] else None


@app.put("/api/v1/publicaciones/<int:pid>")
@token_required
def editar(pid):
    p = propia(pid)
    if not p: return bad("Publicación no encontrada", 404)
    v, err = validar_pub(request.get_json(silent=True) or {})
    if err: return bad(err)
    estado = "en_revision" if p["estado"] == "rechazada" else p["estado"]
    ex("""UPDATE publicaciones SET titulo=%s,descripcion=%s,id_categoria=%s,precio=%s,estado_fisico=%s,tipo_operacion=%s,stock=%s,estado=%s
          WHERE id_publicacion=%s""", (v["titulo"], v["descripcion"], v["idCategoria"], v["precio"], v["estadoFisico"], v["tipoOperacion"], v["stock"], estado, pid))
    return jsonify(pubs_json([q(f"{PUB_SQL} WHERE p.id_publicacion=%s", (pid,), one=True)])[0])


@app.patch("/api/v1/publicaciones/<int:pid>/estado")
@token_required
def estado_pub(pid):
    p = propia(pid); nuevo = (request.get_json(silent=True) or {}).get("estado")
    if not p: return bad("Publicación no encontrada", 404)
    if nuevo not in ("activa", "pausada") or p["estado"] not in ("activa", "pausada"): return bad("Cambio de estado no permitido", 409)
    ex("UPDATE publicaciones SET estado=%s WHERE id_publicacion=%s", (nuevo, pid))
    return jsonify(pubs_json([q(f"{PUB_SQL} WHERE p.id_publicacion=%s", (pid,), one=True)])[0])


@app.delete("/api/v1/publicaciones/<int:pid>")
@token_required
def eliminar(pid):
    p = propia(pid)
    if not p: return bad("Publicación no encontrada", 404)
    activo = q("""SELECT 1 FROM detalle_pedido d JOIN pedidos o ON o.id_pedido=d.id_pedido WHERE d.id_publicacion=%s
                  AND (o.estado IN ('pendiente','aceptado') OR (o.estado='entregado' AND d.fecha_inicio_renta IS NOT NULL)) LIMIT 1""", (pid,), one=True)
    if p["estado"] == "rentada" or activo: return bad("No se puede eliminar: tiene pedidos o rentas activas", 409)
    ex("UPDATE publicaciones SET estado='eliminada' WHERE id_publicacion=%s", (pid,))
    return jsonify({"mensaje": "Publicación eliminada"})


@app.get("/api/v1/mis-publicaciones")
@token_required
def mis_publicaciones():
    return jsonify(pubs_json(q(f"{PUB_SQL} WHERE p.id_vendedor=%s AND p.estado<>'eliminada' ORDER BY p.id_publicacion DESC", (g.user["id_usuario"],))))


# ----------------------------- API: pedidos -----------------------------
class Rechazo(Exception): pass


@app.post("/api/v1/pedidos")
@token_required
def crear_pedido():
    d = request.get_json(silent=True) or {}
    uid, items = g.user["id_usuario"], d.get("items") or []
    if not items or not q("SELECT 1 FROM puntos_entrega WHERE id_punto=%s AND activo=1", (d.get("idPunto"),), one=True): return bad("Pedido inválido")
    c = conn(); c.begin()
    try:
        porv = {}
        for it in items:
            pid, cant = int(it["idPublicacion"]), int(it["cantidad"])
            p = q("SELECT * FROM publicaciones WHERE id_publicacion=%s FOR UPDATE", (pid,), one=True)
            if not p or p["estado"] != "activa" or cant < 1 or p["stock"] < cant: raise Rechazo("Un artículo del pedido ya no está disponible")
            if p["id_vendedor"] == uid: raise Rechazo("No puedes comprar tu propia publicación")
            ini = fin = None
            if p["tipo_operacion"] == "renta":
                ini, fin = date.fromisoformat(it["fechaInicio"]), date.fromisoformat(it["fechaFin"])
                if ini < date.today() or fin <= ini or (fin - ini).days > 30: raise Rechazo("Fechas de renta inválidas")
            porv.setdefault(p["id_vendedor"], []).append((p, cant, ini, fin))
        creados = []
        for vend, lst in porv.items():
            total = sum(float(p["precio"]) * cant * ((fin - ini).days if ini else 1) for p, cant, ini, fin in lst)
            oid = ex("INSERT INTO pedidos (id_comprador,id_vendedor,id_punto,total) VALUES (%s,%s,%s,%s)", (uid, vend, d["idPunto"], total))
            for p, cant, ini, fin in lst:
                ex("""INSERT INTO detalle_pedido (id_pedido,id_publicacion,cantidad,precio_unitario,fecha_inicio_renta,fecha_fin_renta)
                      VALUES (%s,%s,%s,%s,%s,%s)""", (oid, p["id_publicacion"], cant, p["precio"], ini, fin))
                ex("UPDATE publicaciones SET stock=stock-%s WHERE id_publicacion=%s", (cant, p["id_publicacion"]))
            creados.append((oid, vend))
        c.commit()
    except Rechazo as e:
        c.rollback(); return bad(str(e), 409)
    except (KeyError, ValueError, TypeError):
        c.rollback(); return bad("Pedido inválido")
    except Exception:
        c.rollback(); raise
    for oid, vend in creados: notify(vend, "Nuevo pedido", f"Tienes el pedido #{oid} por atender")
    return jsonify(pedidos_json("p.id_pedido=%s", (creados[0][0],))[0]), 201


@app.get("/api/v1/pedidos/mis")
@token_required
def mis_pedidos(): return jsonify(pedidos_json("p.id_comprador=%s", (g.user["id_usuario"],)))


@app.get("/api/v1/pedidos/recibidos")
@token_required
def pedidos_recibidos(): return jsonify(pedidos_json("p.id_vendedor=%s", (g.user["id_usuario"],)))


@app.patch("/api/v1/pedidos/<int:oid>/estado")
@token_required
def estado_pedido(oid):
    o = q("SELECT * FROM pedidos WHERE id_pedido=%s", (oid,), one=True)
    if not o or o["id_vendedor"] != g.user["id_usuario"]: return bad("Pedido no encontrado", 404)
    d = request.get_json(silent=True) or {}
    nuevo = d.get("estado")
    det = q("SELECT * FROM detalle_pedido WHERE id_pedido=%s", (oid,))
    renta = any(x["fecha_inicio_renta"] for x in det)
    permitido = {"pendiente": ["aceptado", "rechazado"], "aceptado": ["entregado"], "entregado": ["devuelto"] if renta else []}
    if nuevo not in permitido.get(o["estado"], []): return bad("Cambio de estado no permitido", 409)
    ex("UPDATE pedidos SET estado=%s, motivo_rechazo=%s WHERE id_pedido=%s", (nuevo, (d.get("motivo") or None) if nuevo == "rechazado" else None, oid))
    for x in det:
        if nuevo in ("rechazado", "devuelto"):
            ex("UPDATE publicaciones SET stock=stock+%s WHERE id_publicacion=%s", (x["cantidad"], x["id_publicacion"]))
            if nuevo == "devuelto": ex("UPDATE publicaciones SET estado='activa' WHERE id_publicacion=%s AND estado='rentada'", (x["id_publicacion"],))
        elif nuevo == "aceptado" and x["fecha_inicio_renta"]:
            ex("UPDATE publicaciones SET estado='rentada' WHERE id_publicacion=%s AND estado='activa' AND stock=0", (x["id_publicacion"],))
    notify(o["id_comprador"], "Tu pedido cambió", f"El pedido #{oid} ahora está: {nuevo}")
    return jsonify(pedidos_json("p.id_pedido=%s", (oid,))[0])


# ----------------------------- API: calificaciones, reportes, perfil -----------------------------
@app.post("/api/v1/calificaciones")
@token_required
def calificar():
    d = request.get_json(silent=True) or {}
    o = q("SELECT * FROM pedidos WHERE id_pedido=%s", (d.get("idPedido"),), one=True)
    est, com = d.get("estrellas"), (d.get("comentario") or "").strip()
    if not o or o["id_comprador"] != g.user["id_usuario"]: return bad("Pedido no encontrado", 404)
    if o["estado"] not in ("entregado", "devuelto"): return bad("Solo puedes calificar pedidos entregados", 409)
    if not isinstance(est, int) or not 1 <= est <= 5 or len(com) > 300: return bad("Calificación inválida")
    if q("SELECT 1 FROM calificaciones WHERE id_pedido=%s", (o["id_pedido"],), one=True): return bad("Este pedido ya fue calificado", 409)
    ex("INSERT INTO calificaciones (id_pedido,id_vendedor,estrellas,comentario) VALUES (%s,%s,%s,%s)", (o["id_pedido"], o["id_vendedor"], est, com or None))
    return jsonify({"mensaje": "Gracias por tu calificación"}), 201


MOTIVOS = ("Contenido inapropiado", "Posible fraude", "Artículo prohibido", "Información falsa")


@app.post("/api/v1/reportes")
@token_required
def reportar():
    d = request.get_json(silent=True) or {}
    if d.get("motivo") not in MOTIVOS: return bad("Motivo no válido")
    if not q("SELECT 1 FROM publicaciones WHERE id_publicacion=%s AND estado<>'eliminada'", (d.get("idPublicacion"),), one=True): return bad("Publicación no encontrada", 404)
    if q("SELECT 1 FROM reportes WHERE id_publicacion=%s AND id_usuario=%s", (d["idPublicacion"], g.user["id_usuario"]), one=True): return bad("Ya reportaste esta publicación", 409)
    ex("INSERT INTO reportes (id_publicacion,id_usuario,motivo) VALUES (%s,%s,%s)", (d["idPublicacion"], g.user["id_usuario"], d["motivo"]))
    return jsonify({"mensaje": "Reporte enviado"}), 201


@app.get("/api/v1/usuarios/me")
@token_required
def me(): return jsonify(user_json(g.user))


@app.put("/api/v1/usuarios/me")
@token_required
def actualizar_me():
    d = request.get_json(silent=True) or {}
    nombre, tel = (d.get("nombre") or "").strip(), (d.get("telefono") or "").strip() or None
    if not nombre or (tel and not re.fullmatch(r"\d{10}", tel)): return bad("Nombre o teléfono inválidos")
    ex("UPDATE usuarios SET nombre=%s, carrera=%s, telefono=%s WHERE id_usuario=%s", (nombre, (d.get("carrera") or "").strip() or None, tel, g.user["id_usuario"]))
    return jsonify(user_json(q("SELECT * FROM usuarios WHERE id_usuario=%s", (g.user["id_usuario"],), one=True)))


@app.get("/api/v1/usuarios/<int:uid>")
@token_required
def usuario(uid):
    u = q("SELECT * FROM usuarios WHERE id_usuario=%s AND estado='activo'", (uid,), one=True)
    return jsonify(user_json(u, privado=(uid == g.user["id_usuario"]))) if u else bad("Usuario no encontrado", 404)


@app.post("/api/v1/dispositivos")
@token_required
def dispositivo():
    t = ((request.get_json(silent=True) or {}).get("token") or "").strip()
    if not t: return bad("Token requerido")
    ex("""INSERT INTO dispositivos (id_usuario, token_fcm) VALUES (%s,%s)
          ON DUPLICATE KEY UPDATE id_usuario=VALUES(id_usuario)""", (g.user["id_usuario"], t))
    return jsonify({"mensaje": "ok"})


# ----------------------------- PANEL WEB DE ADMINISTRACIÓN -----------------------------
def admin_required(f):
    @wraps(f)
    def w(*a, **k):
        if not session.get("admin_id"): return redirect(url_for("admin_login"))
        return f(*a, **k)
    return w


@app.before_request
def csrf_admin():
    if request.path.startswith("/admin") and request.method == "POST" and request.path != "/admin/login":
        if not session.get("csrf") or request.form.get("csrf") != session["csrf"]: return "Solicitud inválida", 400


@app.context_processor
def inject():
    if "csrf" not in session: session["csrf"] = os.urandom(16).hex()
    return {"csrf": session["csrf"], "admin": session.get("admin_nombre")}


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        u, err = intentar_login(request.form.get("correo", ""), request.form.get("password", ""))
        if err or u["rol"] != "admin":
            flash(err[0] if err else "Credenciales incorrectas"); return render_template("login.html"), 401
        session.clear(); session.permanent = True
        session.update(admin_id=u["id_usuario"], admin_nombre=u["nombre"], csrf=os.urandom(16).hex())
        return redirect(url_for("admin_home"))
    return render_template("login.html")


@app.get("/admin/logout")
def admin_logout(): session.clear(); return redirect(url_for("admin_login"))


@app.get("/admin")
@admin_required
def admin_home():
    n = lambda sql: q(sql, one=True)["n"]
    stats = {"Usuarios": n("SELECT COUNT(*) n FROM usuarios WHERE rol='usuario'"), "Publicaciones activas": n("SELECT COUNT(*) n FROM publicaciones WHERE estado='activa'"),
             "En revisión": n("SELECT COUNT(*) n FROM publicaciones WHERE estado='en_revision'"),
             "Pedidos del mes": n("SELECT COUNT(*) n FROM pedidos WHERE fecha_pedido>=DATE_FORMAT(NOW(),'%Y-%m-01')"),
             "Reportes pendientes": n("SELECT COUNT(*) n FROM reportes WHERE estado='pendiente'")}
    cats = q("""SELECT c.nombre, COUNT(p.id_publicacion) n FROM categorias c LEFT JOIN publicaciones p ON p.id_categoria=c.id_categoria
                AND p.estado='activa' GROUP BY c.id_categoria ORDER BY n DESC LIMIT 5""")
    return render_template("home.html", stats=stats, cats=cats)


@app.get("/admin/publicaciones")
@admin_required
def admin_pubs():
    vista = request.args.get("vista", "revision")
    if vista == "reportadas":
        rows = q(f"""{PUB_SQL} WHERE p.estado<>'eliminada' AND p.id_publicacion IN (SELECT id_publicacion FROM reportes WHERE estado='pendiente')""")
    else:
        rows = q(f"{PUB_SQL} WHERE p.estado='en_revision' ORDER BY p.id_publicacion")
    pubs = pubs_json(rows)
    for p in pubs: p["reportes"] = q("SELECT motivo, fecha FROM reportes WHERE id_publicacion=%s AND estado='pendiente'", (p["id"],))
    return render_template("publicaciones.html", pubs=pubs, vista=vista)


@app.post("/admin/publicaciones/<int:pid>/<accion>")
@admin_required
def admin_pub_accion(pid, accion):
    motivo = (request.form.get("motivo") or "").strip()[:200] or None
    if accion not in ("aprobar", "rechazar", "eliminar", "atender"): return "Acción inválida", 400
    if accion == "rechazar" and not motivo:
        flash("El motivo es obligatorio al rechazar"); return redirect(request.referrer or url_for("admin_pubs"))
    if accion == "atender":
        ex("UPDATE reportes SET estado='atendido' WHERE id_publicacion=%s", (pid,))
    else:
        estado = {"aprobar": "activa", "rechazar": "rechazada", "eliminar": "eliminada"}[accion]
        ex("UPDATE publicaciones SET estado=%s WHERE id_publicacion=%s", (estado, pid))
        ex("INSERT INTO bitacora_moderacion (id_admin,id_publicacion,accion,motivo) VALUES (%s,%s,%s,%s)", (session["admin_id"], pid, accion, motivo))
        if accion == "eliminar": ex("UPDATE reportes SET estado='atendido' WHERE id_publicacion=%s", (pid,))
    flash("Acción realizada")
    return redirect(request.referrer or url_for("admin_pubs"))


@app.get("/admin/usuarios")
@admin_required
def admin_usuarios():
    t = request.args.get("q", "").strip()
    rows = q("SELECT * FROM usuarios WHERE rol='usuario' AND (nombre LIKE %s OR correo LIKE %s) ORDER BY id_usuario DESC LIMIT 100", (f"%{t}%", f"%{t}%"))
    return render_template("usuarios.html", users=rows, t=t)


@app.post("/admin/usuarios/<int:uid>/<accion>")
@admin_required
def admin_usuario_accion(uid, accion):
    if accion not in ("bloquear", "reactivar"): return "Acción inválida", 400
    ex("UPDATE usuarios SET estado=%s WHERE id_usuario=%s AND rol='usuario'", ("bloqueado" if accion == "bloquear" else "activo", uid))
    flash("Cuenta actualizada")
    return redirect(request.referrer or url_for("admin_usuarios"))


@app.route("/admin/catalogos", methods=["GET", "POST"])
@admin_required
def admin_catalogos():
    if request.method == "POST":
        f, t = request.form, request.form.get("tipo")
        try:
            if t == "categoria" and f.get("nombre"): ex("INSERT INTO categorias (nombre) VALUES (%s)", (f["nombre"].strip()[:50],))
            elif t == "punto" and f.get("nombre"): ex("INSERT INTO puntos_entrega (nombre,referencia,horario) VALUES (%s,%s,%s)", (f["nombre"].strip()[:80], f.get("referencia", "")[:150], f.get("horario", "")[:60]))
            elif t == "toggle_categoria":
                n = q("SELECT COUNT(*) n FROM publicaciones WHERE id_categoria=%s AND estado='activa'", (f["id"],), one=True)["n"]
                cur = q("SELECT activa FROM categorias WHERE id_categoria=%s", (f["id"],), one=True)
                if cur and cur["activa"] and n: flash("No puedes desactivar una categoría con publicaciones activas")
                else: ex("UPDATE categorias SET activa=1-activa WHERE id_categoria=%s", (f["id"],))
            elif t == "toggle_punto": ex("UPDATE puntos_entrega SET activo=1-activo WHERE id_punto=%s", (f["id"],))
        except pymysql.err.IntegrityError: flash("Ese nombre ya existe")
        return redirect(url_for("admin_catalogos"))
    return render_template("catalogos.html", cats=q("SELECT * FROM categorias ORDER BY nombre"), puntos=q("SELECT * FROM puntos_entrega ORDER BY nombre"))


def filtrar_pedidos():
    w, a = ["1=1"], []
    if request.args.get("estado"): w.append("p.estado=%s"); a.append(request.args["estado"])
    if request.args.get("tipo") == "renta": w.append("EXISTS(SELECT 1 FROM detalle_pedido d WHERE d.id_pedido=p.id_pedido AND d.fecha_inicio_renta IS NOT NULL)")
    if request.args.get("tipo") == "compra": w.append("NOT EXISTS(SELECT 1 FROM detalle_pedido d WHERE d.id_pedido=p.id_pedido AND d.fecha_inicio_renta IS NOT NULL)")
    if request.args.get("desde"): w.append("DATE(p.fecha_pedido)>=%s"); a.append(request.args["desde"])
    if request.args.get("hasta"): w.append("DATE(p.fecha_pedido)<=%s"); a.append(request.args["hasta"])
    return q(f"""SELECT p.id_pedido, p.estado, p.total, p.fecha_pedido, c.nombre comprador, v.nombre vendedor, pe.nombre punto
                 FROM pedidos p JOIN usuarios c ON c.id_usuario=p.id_comprador JOIN usuarios v ON v.id_usuario=p.id_vendedor
                 JOIN puntos_entrega pe ON pe.id_punto=p.id_punto WHERE {' AND '.join(w)} ORDER BY p.id_pedido DESC LIMIT 500""", a)


@app.get("/admin/pedidos")
@admin_required
def admin_pedidos(): return render_template("pedidos.html", rows=filtrar_pedidos(), f=request.args)


@app.get("/admin/pedidos.csv")
@admin_required
def admin_pedidos_csv():
    out = io.StringIO(); w = csv.writer(out)
    w.writerow(["pedido", "estado", "total", "fecha", "comprador", "vendedor", "punto"])
    for r in filtrar_pedidos(): w.writerow([r["id_pedido"], r["estado"], r["total"], r["fecha_pedido"], r["comprador"], r["vendedor"], r["punto"]])
    return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=pedidos.csv"})


if __name__ == "__main__":
    app.run(debug=True)
