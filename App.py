import os
from functools import wraps
from dotenv import load_dotenv
from flask import Flask, request, jsonify, render_template, redirect, url_for, flash, session
from flask_mysqldb import MySQL
from flask_jwt_extended import JWTManager, create_access_token, jwt_required, decode_token


load_dotenv(override=True)

app = Flask(__name__)

# Conexion a la BD
app.config['MYSQL_HOST'] = os.environ['DB_HOST']
app.config['MYSQL_USER']= os.environ['DB_USER']
app.config['MYSQL_PASSWORD'] = os.environ['DB_PASSWORD']
app.config['MYSQL_DB'] = os.environ['DB_NAME']
app.config['MYSQL_CURSORCLASS'] = 'DictCursor' 

app.config['JWT_SECRET_KEY'] = os.environ['JWT_SECRET']

# Necesaria para firmar la sesión y poder usar flash()
app.config['SECRET_KEY'] = os.environ.get('FLASK_SECRET', os.environ['JWT_SECRET'])

mysql = MySQL(app)
jwt = JWTManager(app)


@app.after_request
def sin_cache(respuesta):
    """Evita que el navegador muestre páginas HTML guardadas de antes."""
    if respuesta.content_type.startswith('text/html'):
        respuesta.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    return respuesta


# ---------------------------------------------------------------------------
# Helpers para las vistas HTML (DictCursor => las filas son diccionarios)
# ---------------------------------------------------------------------------

def obtener_libros():
    cursor = mysql.connection.cursor()
    cursor.execute("SELECT id, titulo, autor, stock FROM libros ORDER BY id")
    libros = cursor.fetchall()
    cursor.close()
    return libros


def obtener_libro(id):
    cursor = mysql.connection.cursor()
    cursor.execute("SELECT id, titulo, autor, stock FROM libros WHERE id = %s", (id,))
    libro = cursor.fetchone()
    cursor.close()
    return libro


def obtener_datos_prestamos():
    """Devuelve (libros con stock > 0, préstamos pendientes con título de libro)."""
    cursor = mysql.connection.cursor()

    cursor.execute("""
        SELECT id, titulo, stock
        FROM libros
        WHERE stock > 0
        ORDER BY titulo
    """)
    libros = cursor.fetchall()

    cursor.execute("""
        SELECT p.id, l.titulo AS libro, p.estudiante, p.fecha_prestamo, p.estado
        FROM prestamos p
        INNER JOIN libros l ON l.id = p.libro_id
        WHERE p.estado = 'pendiente'
        ORDER BY p.id
    """)
    prestamos = cursor.fetchall()

    cursor.close()
    return libros, prestamos


def registrar_prestamo_en_bd(libro_id, estudiante):
    """Registra un préstamo de forma atómica. Devuelve (ok, mensaje)."""
    cursor = mysql.connection.cursor()

    cursor.execute("SELECT stock FROM libros WHERE id = %s FOR UPDATE", (libro_id,))
    libro = cursor.fetchone()

    if libro is None:
        cursor.close()
        return False, "Libro no encontrado"

    if libro['stock'] <= 0:
        mysql.connection.rollback()
        cursor.close()
        return False, "No hay ejemplares disponibles"

    cursor.execute(
        "UPDATE libros SET stock = stock - 1 WHERE id = %s AND stock > 0",
        (libro_id,)
    )
    cursor.execute(
        "INSERT INTO prestamos (libro_id, estudiante) VALUES (%s, %s)",
        (libro_id, estudiante)
    )
    mysql.connection.commit()
    cursor.close()
    return True, "Préstamo registrado correctamente"


def sesion_con_jwt():
    """
    Comprueba que la sesión del navegador tenga un JWT válido.
    Se usa para proteger las acciones HTML (la API sigue usando @jwt_required()).
    """
    token = session.get('access_token')
    if not token:
        return False
    try:
        decode_token(token)   # verifica firma y fecha de expiración
        return True
    except Exception:
        session.pop('access_token', None)
        session.pop('usuario', None)
        return False


def pagina_protegida(vista):
    """Sin JWT válido, las páginas del sistema vuelven al login."""
    @wraps(vista)
    def envolvente(*args, **kwargs):
        if not sesion_con_jwt():
            return redirect(url_for('inicio'))
        return vista(*args, **kwargs)
    return envolvente


# ---------------------------------------------------------------------------
# Páginas HTML
# ---------------------------------------------------------------------------

@app.route('/')
def inicio():
    """
    Página principal:
      - sin sesión  -> solo el formulario de login (sin barra ni datos)
      - con sesión  -> bienvenida completa con barra de navegación y más
    """
    if not sesion_con_jwt():
        return render_template('login.html')

    return render_template('bienvenida.html', usuario=session.get('usuario'))


@app.route('/bienvenida')
def bienvenida():
    """Ruta alterna de la bienvenida (evita la caché del navegador en '/')."""
    return inicio()


@app.route('/health')
def health():
    """Comprobación JSON (antes la devolvía la raíz '/')."""
    return jsonify({"mensaje": "API Biblioteca funcionando"})



@app.route('/login', methods=['POST'])
def login():
    """
    Acepta dos formatos:
      - JSON (API):  {"username": "admin", "password": "123"} -> token JWT
      - Formulario (página de bienvenida): guarda el JWT en la sesión y redirige.
    """
    if request.is_json:
        datos = request.get_json(silent=True) or {}
    else:
        datos = request.form

    username = datos.get('username')
    password = datos.get('password')

    if username == 'admin' and password == '123':
        token = create_access_token(identity=username)

        if request.is_json:
            return jsonify(access_token=token)

        # Flujo HTML: el JWT viaja en una cookie de sesión firmada
        session['access_token'] = token
        session['usuario'] = username
        flash('Sesión iniciada correctamente.', 'success')
        return redirect(url_for('inicio'))

    if request.is_json:
        return jsonify({"error": "credenciales incorrectas"}), 401

    flash('Credenciales incorrectas.', 'error')
    return redirect(url_for('inicio'))


@app.route('/logout')
def logout():
    session.clear()
    flash('Sesión cerrada correctamente.', 'success')
    return redirect(url_for('inicio'))



@app.route('/libros')
@pagina_protegida
def lista_de_libros():
    return render_template('lista_libros.html', libros=obtener_libros())

@app.route('/registrar-libro', methods=['GET', 'POST'])
@pagina_protegida
def registro_de_libros():
    if request.method == 'POST':
        if not sesion_con_jwt():
            flash('Inicia sesión para registrar libros.', 'error')
            return redirect(url_for('inicio'))
        titulo = request.form.get('titulo', '').strip()
        autor = request.form.get('autor', '').strip()
        stock_raw = request.form.get('stock', '')

        if not titulo or not autor or not stock_raw:
            flash('Complete todos los campos.', 'error')
        else:
            try:
                stock = int(stock_raw)
                if stock < 0:
                    raise ValueError
            except ValueError:
                flash('El stock debe ser un número entero no negativo.', 'error')
            else:
                cursor = mysql.connection.cursor()
                cursor.execute(
                    "INSERT INTO libros (titulo, autor, stock) VALUES (%s, %s, %s)",
                    (titulo, autor, stock)
                )
                mysql.connection.commit()
                cursor.close()

                flash('Libro registrado correctamente.', 'success')
                return redirect(url_for('lista_de_libros'))

        # Si hubo error, conservamos lo que escribió el usuario
        return render_template(
            'registrar_libro.html',
            titulo=titulo,
            autor=autor,
            stock=stock_raw
        )

    return render_template('registrar_libro.html')

@app.route('/buscar-libro', methods=['GET'])
@pagina_protegida
def buscar_libro():
    id_buscado = request.args.get('id', '').strip()
    libro = None
    error = None

    if id_buscado:
        if not id_buscado.isdigit() or int(id_buscado) <= 0:
            error = 'Ingrese un ID válido (número entero positivo).'
        else:
            libro = obtener_libro(int(id_buscado))
            if libro is None:
                error = 'No existe un libro con ese ID.'

    return render_template(
        'buscar_libro.html',
        id_buscado=id_buscado,
        libro=libro,
        error=error
    )

@app.route('/modificar-libro/<int:id>', methods=['GET', 'POST'])
@pagina_protegida
def pagina_modificar_libro(id):
    libro = obtener_libro(id)

    if libro is None:
        flash('No existe un libro con ese ID.', 'error')
        return redirect(url_for('lista_de_libros'))

    if request.method == 'POST':
        if not sesion_con_jwt():
            flash('Inicia sesión para modificar libros.', 'error')
            return redirect(url_for('inicio'))
        titulo = request.form.get('titulo', '').strip()
        autor = request.form.get('autor', '').strip()
        stock_raw = request.form.get('stock', '')

        if not titulo or not autor or not stock_raw:
            flash('Complete todos los campos.', 'error')
        else:
            try:
                stock = int(stock_raw)
                if stock < 0:
                    raise ValueError
            except ValueError:
                flash('El stock debe ser un número entero no negativo.', 'error')
            else:
                cursor = mysql.connection.cursor()
                cursor.execute(
                    "UPDATE libros SET titulo = %s, autor = %s, stock = %s WHERE id = %s",
                    (titulo, autor, stock, id)
                )
                mysql.connection.commit()
                cursor.close()

                flash('Libro modificado correctamente.', 'success')
                return redirect(url_for('lista_de_libros'))

        # Error: mostramos lo que el usuario escribió
        libro = {
            'id': id,
            'titulo': titulo,
            'autor': autor,
            'stock': stock_raw
        }

    return render_template('modificar_libro.html', libro=libro)


@app.route('/libros/<int:id>/eliminar', methods=['POST'])
@pagina_protegida
def eliminar_libro_html(id):
    if not sesion_con_jwt():
        flash('Inicia sesión para eliminar libros.', 'error')
        return redirect(url_for('inicio'))

    cursor = mysql.connection.cursor()

    cursor.execute("SELECT COUNT(*) AS total FROM prestamos WHERE libro_id = %s", (id,))
    if cursor.fetchone()['total'] > 0:
        cursor.close()
        flash('No se puede eliminar: el libro tiene préstamos registrados.', 'error')
        return redirect(url_for('lista_de_libros'))

    cursor.execute("DELETE FROM libros WHERE id = %s", (id,))
    mysql.connection.commit()
    cursor.close()

    flash('Libro eliminado correctamente.', 'success')
    return redirect(url_for('lista_de_libros'))


@app.route('/prestamos')
@pagina_protegida
def listado_de_prestamos():
    """Alias de /biblioteca; mantiene el status 200 que espera verificar.sh."""
    libros, prestamos = obtener_datos_prestamos()
    return render_template('prestamo.html', libros=libros, prestamos=prestamos)


# GET /api/libros/
@app.route('/api/libros/', methods = ['GET'])
def listar_libros():
    cursor = mysql.connection.cursor()
    sql = "SELECT * FROM libros"
    cursor.execute(sql)
    libros = cursor.fetchall()
    cursor.close()
    return jsonify(libros)

#GET /api/libros/<id>
@app.route('/api/libros/<int:id>', methods = ['GET'])
def listar_libro(id):
    cursor = mysql.connection.cursor()
    sql = "SELECT * FROM libros WHERE id = %s"
    cursor.execute(sql,(id,))
    libro = cursor.fetchone()
    cursor.close()

    if libro is None:
        return jsonify({"error": "Libro no encontrado"}), 404
    return jsonify(libro)

# POST /api/libros   para registrar un libro
# JWT: el decorador de ruta va arriba y jwt_required() abajo
@app.route('/api/libros', methods=['POST'])
@jwt_required()
def registrar_libro():
    #proteccion de datos
    #token = request.headers.get('Authorization')
    #if token != 'Bearer: 12345':
    #    return jsonify({"error ": "no autorizado"}), 401
    
    
    
    datos = request.get_json(silent=True)

    titulo = datos.get('titulo')
    autor = datos.get('autor')
    stock = datos.get('stock')
    
    cursor = mysql.connection.cursor()
    sql = "INSERT INTO libros (titulo, autor, stock) VALUES (%s, %s, %s)"
    cursor.execute(sql, (titulo, autor, stock))
    mysql.connection.commit()
    cursor.close()

    return jsonify({"mensaje":"Libro registrado"}),201

# PUT modificaar un libro con id
# PUT /api/libros/<id>
@app.route('/api/libros/<int:id>', methods = ['PUT'])
def modificar_libro(id):
    datos = request.get_json(silent=True)

    titulo = datos.get('titulo')
    autor = datos.get('autor')
    stock = datos.get('stock')

    cursor = mysql.connection.cursor()
    sql = "UPDATE libros SET titulo = %s, autor = %s, stock = %s WHERE id = %s"
    cursor.execute(sql, (titulo, autor, stock, id))
    mysql.connection.commit()
    cursor.close()

    return jsonify({"mensaje": "libro modificado", "id": id}),200

# DELETE elimina un libro con id
# DELETE /api/libros/id
@app.route('/api/libros/<int:id>', methods = ['DELETE'])
def eliminar_libro(id):
    #verificar si el libro tiene prestamos
    sql = "SELECT count(*) as total FROM prestamos WHERE libro_id = %s"
    cursor = mysql.connection.cursor()
    cursor.execute(sql, (id,))

    resultado = cursor.fetchone()
    if resultado['total'] > 0:
        return jsonify({"error": "no se puede eliminar el libro"}),400

    sql = "DELETE FROM libros WHERE id = %s"
    cursor.execute(sql, (id,))
    mysql.connection.commit()
    cursor.close()
    return jsonify({"mensaje": "Libro eliminado", "id":id}),200

# GET /api/prestamos/
@app.route('/api/prestamos', methods=['GET'])
def listar_prestamos():
    cursor = mysql.connection.cursor()
    #sql = "SELECT * FROM prestamos"
    sql = """SELECT p.id, p.libro_id, l.titulo AS libro, p.estudiante, p.fecha_prestamo, p.estado, p.fecha_devolucion
             FROM prestamos p
             INNER JOIN libros l ON l.id = p.libro_id
             ORDER BY p.id"""
    datos = cursor.execute(sql)
    prestamos = cursor.fetchall()
    return jsonify(prestamos)


#POST /api/prestamos
@app.route('/api/prestamos', methods=['POST'])
def registrar_prestamo():
    datos = request.get_json(silent=True)
    libro_id = datos.get('libro_id')
    estudiante = datos.get('estudiante')

    cursor = mysql.connection.cursor()

    sql = "SELECT stock FROM libros WHERE id = %s FOR UPDATE"
    cursor.execute(sql,(libro_id,))
    libro = cursor.fetchone()

    if libro['stock'] <= 0:
        mysql.connection.rollback()
        return jsonify({"error":"No hay ejemplares"}),409

    sql = "UPDATE libros SET stock = stock - 1  WHERE id = %s AND stock > 0"
    cursor.execute(sql,(libro_id,))

    sql = "INSERT INTO prestamos (libro_id, estudiante) VALUES (%s, %s)"
    cursor.execute(sql,(libro_id,estudiante))

    mysql.connection.commit()
    cursor.close()

    return jsonify({"mensaje":"Prestamo registrado"}),201

# PATCH /api/prestamos/<id>
@app.route('/api/prestamos/<int:id>', methods = ['PATCH'])
def devolver_prestamos(id):
    #datos = request.get_json(silent=True)
    cursor = mysql.connection.cursor();

    sql="SELECT libro_id FROM prestamos WHERE id = %s"
    cursor.execute(sql,(id,))
    prestamo_inicial = cursor.fetchone()
    libro_id = prestamo_inicial['libro_id']

    sql = "SELECT id FROM libros WHERE id = %s FOR UPDATE"
    cursor.execute(sql,(libro_id,))

    sql = "SELECT estado FROM prestamos WHERE id = %s FOR UPDATE"
    cursor.execute(sql,(id,))

    prestamo = cursor.fetchone()

    if prestamo['estado'] == 'devuelto':
        mysql.connection.rollback()
        return jsonify({"error":"Pretamos ya devuelto"}),409

    sql = "UPDATE prestamos SET estado = 'devuelto', fecha_devolucion = NOW() WHERE id = %s "
    cursor.execute(sql, (id,))

    sql = "UPDATE libros SET stock = stock + 1 WHERE id = %s"
    cursor.execute(sql,(libro_id,))
    mysql.connection.commit()
    cursor.close()

    return jsonify({"mensaje":"Devolucion registrada correctamente", "id":id}),200 


@app.route('/biblioteca', methods=['GET', 'POST'])
@pagina_protegida
def pagina_biblioteca():
    if request.method == 'POST':
        if not sesion_con_jwt():
            flash('Inicia sesión para registrar préstamos.', 'error')
            return redirect(url_for('inicio'))
        libro_id = request.form.get('libro', '')
        estudiante = request.form.get('estudiante', '').strip()

        if not libro_id or not estudiante:
            flash('Seleccione un libro y escriba el nombre del estudiante.', 'error')
        else:
            try:
                libro_id = int(libro_id)
            except ValueError:
                flash('ID de libro no válido.', 'error')
            else:
                ok, mensaje = registrar_prestamo_en_bd(libro_id, estudiante)
                flash(mensaje, 'success' if ok else 'error')

        return redirect(url_for('pagina_biblioteca'))

    libros, prestamos = obtener_datos_prestamos()
    return render_template('prestamo.html', libros=libros, prestamos=prestamos)


@app.route('/prestamos/<int:id>/devolver', methods=['POST'])
@pagina_protegida
def devolver_prestamo_html(id):
    if not sesion_con_jwt():
        flash('Inicia sesión para devolver préstamos.', 'error')
        return redirect(url_for('inicio'))

    cursor = mysql.connection.cursor()

    cursor.execute("SELECT libro_id, estado FROM prestamos WHERE id = %s FOR UPDATE", (id,))
    prestamo = cursor.fetchone()

    if prestamo is None:
        cursor.close()
        flash('Préstamo no encontrado.', 'error')
        return redirect(url_for('pagina_biblioteca'))

    if prestamo['estado'] == 'devuelto':
        mysql.connection.rollback()
        cursor.close()
        flash('El préstamo ya estaba devuelto.', 'error')
        return redirect(url_for('pagina_biblioteca'))

    cursor.execute(
        "UPDATE prestamos SET estado = 'devuelto', fecha_devolucion = NOW() WHERE id = %s",
        (id,)
    )
    cursor.execute(
        "UPDATE libros SET stock = stock + 1 WHERE id = %s",
        (prestamo['libro_id'],)
    )
    mysql.connection.commit()
    cursor.close()

    flash('Devolución registrada correctamente.', 'success')
    return redirect(url_for('pagina_biblioteca'))


if __name__ == '__main__':
    app.run(debug=True)    