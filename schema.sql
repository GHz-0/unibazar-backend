-- UniBazar · esquema para TiDB Cloud (compatible con MySQL). Ejecutar completo en el editor SQL del clúster.
CREATE DATABASE IF NOT EXISTS unibazar CHARACTER SET utf8mb4;
USE unibazar;

CREATE TABLE IF NOT EXISTS usuarios (
  id_usuario INT AUTO_INCREMENT PRIMARY KEY,
  nombre VARCHAR(80) NOT NULL,
  correo VARCHAR(120) NOT NULL UNIQUE,
  contrasena_hash VARCHAR(255) NOT NULL,
  carrera VARCHAR(80),
  telefono VARCHAR(10),
  foto_url VARCHAR(255),
  rol ENUM('usuario','admin') NOT NULL DEFAULT 'usuario',
  estado ENUM('activo','bloqueado') NOT NULL DEFAULT 'activo',
  intentos_fallidos INT NOT NULL DEFAULT 0,
  bloqueado_hasta DATETIME NULL,
  fecha_registro DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS categorias (
  id_categoria INT AUTO_INCREMENT PRIMARY KEY,
  nombre VARCHAR(50) NOT NULL UNIQUE,
  activa TINYINT(1) NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS puntos_entrega (
  id_punto INT AUTO_INCREMENT PRIMARY KEY,
  nombre VARCHAR(80) NOT NULL,
  referencia VARCHAR(150),
  horario VARCHAR(60),
  activo TINYINT(1) NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS publicaciones (
  id_publicacion INT AUTO_INCREMENT PRIMARY KEY,
  id_vendedor INT NOT NULL,
  id_categoria INT NOT NULL,
  titulo VARCHAR(100) NOT NULL,
  descripcion TEXT NOT NULL,
  precio DECIMAL(10,2) NOT NULL,
  estado_fisico ENUM('nuevo','como nuevo','usado') NOT NULL,
  tipo_operacion ENUM('venta','renta') NOT NULL,
  stock INT NOT NULL DEFAULT 1,
  estado ENUM('en_revision','activa','pausada','rentada','rechazada','eliminada') NOT NULL DEFAULT 'en_revision',
  fecha_publicacion DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_pub_estado (estado, id_categoria),
  FOREIGN KEY (id_vendedor) REFERENCES usuarios(id_usuario),
  FOREIGN KEY (id_categoria) REFERENCES categorias(id_categoria)
);
CREATE TABLE IF NOT EXISTS imagenes_publicacion (
  id_imagen INT AUTO_INCREMENT PRIMARY KEY,
  id_publicacion INT NOT NULL,
  url VARCHAR(255) NOT NULL,
  orden TINYINT NOT NULL DEFAULT 0,
  FOREIGN KEY (id_publicacion) REFERENCES publicaciones(id_publicacion)
);
CREATE TABLE IF NOT EXISTS pedidos (
  id_pedido INT AUTO_INCREMENT PRIMARY KEY,
  id_comprador INT NOT NULL,
  id_vendedor INT NOT NULL,
  id_punto INT NOT NULL,
  total DECIMAL(10,2) NOT NULL,
  metodo_pago VARCHAR(30) NOT NULL DEFAULT 'simulado',
  estado ENUM('pendiente','aceptado','entregado','devuelto','rechazado') NOT NULL DEFAULT 'pendiente',
  motivo_rechazo VARCHAR(200),
  fecha_pedido DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_ped_comprador (id_comprador),
  INDEX idx_ped_vendedor (id_vendedor),
  FOREIGN KEY (id_comprador) REFERENCES usuarios(id_usuario),
  FOREIGN KEY (id_vendedor) REFERENCES usuarios(id_usuario),
  FOREIGN KEY (id_punto) REFERENCES puntos_entrega(id_punto)
);
CREATE TABLE IF NOT EXISTS detalle_pedido (
  id_detalle INT AUTO_INCREMENT PRIMARY KEY,
  id_pedido INT NOT NULL,
  id_publicacion INT NOT NULL,
  cantidad INT NOT NULL,
  precio_unitario DECIMAL(10,2) NOT NULL,
  fecha_inicio_renta DATE NULL,
  fecha_fin_renta DATE NULL,
  FOREIGN KEY (id_pedido) REFERENCES pedidos(id_pedido),
  FOREIGN KEY (id_publicacion) REFERENCES publicaciones(id_publicacion)
);
CREATE TABLE IF NOT EXISTS favoritos (
  id_usuario INT NOT NULL,
  id_publicacion INT NOT NULL,
  fecha DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id_usuario, id_publicacion)
);
CREATE TABLE IF NOT EXISTS calificaciones (
  id_calificacion INT AUTO_INCREMENT PRIMARY KEY,
  id_pedido INT NOT NULL UNIQUE,
  id_vendedor INT NOT NULL,
  estrellas TINYINT NOT NULL,
  comentario VARCHAR(300),
  fecha DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS reportes (
  id_reporte INT AUTO_INCREMENT PRIMARY KEY,
  id_publicacion INT NOT NULL,
  id_usuario INT NOT NULL,
  motivo VARCHAR(60) NOT NULL,
  estado ENUM('pendiente','atendido') NOT NULL DEFAULT 'pendiente',
  fecha DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_reporte (id_publicacion, id_usuario)
);
CREATE TABLE IF NOT EXISTS dispositivos (
  id_dispositivo INT AUTO_INCREMENT PRIMARY KEY,
  id_usuario INT NOT NULL,
  token_fcm VARCHAR(255) NOT NULL UNIQUE,
  fecha_registro DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS bitacora_moderacion (
  id_registro INT AUTO_INCREMENT PRIMARY KEY,
  id_admin INT NOT NULL,
  id_publicacion INT NOT NULL,
  accion ENUM('aprobar','rechazar','eliminar') NOT NULL,
  motivo VARCHAR(200),
  fecha DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Datos iniciales
INSERT IGNORE INTO categorias (nombre) VALUES ('Libros'),('Calculadoras'),('Batas'),('Kits de electrónica'),('Herramientas');
INSERT INTO puntos_entrega (nombre, referencia, horario)
SELECT * FROM (SELECT 'Biblioteca' n,'Entrada principal' r,'9:00 - 18:00' h UNION ALL
               SELECT 'Cafetería central','Junto a la fuente','9:00 - 17:00' UNION ALL
               SELECT 'Edificio de Sistemas','Planta baja','10:00 - 16:00') t
WHERE NOT EXISTS (SELECT 1 FROM puntos_entrega);
