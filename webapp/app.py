import os

from flask import Flask, render_template, request
import psycopg2
from psycopg2.extras import RealDictCursor
import requests
import redis

app = Flask(__name__)

PAGE_SIZE = 25

ORDENES = {
    'salario_desc': 'Salario: de mayor a menor',
    'salario_asc': 'Salario: de menor a mayor',
    'reciente': 'Más recientes',
    'pais': 'País',
}

ORDENES_COMPARAR = {
    'ofertas': 'Nº de ofertas',
    'delta': 'Mayor diferencia salarial',
    'rol': 'Nombre del rol (A-Z)',
}

OLLAMA_URL = os.environ.get('OLLAMA_URL', 'http://llm:11434')
OLLAMA_MODEL = os.environ.get('OLLAMA_MODEL', 'llama3.2:1b')


def get_db_connection():
    password = os.environ.get('DB_PASSWORD')
    if not password:
        with open(os.environ.get('DB_PASSWORD_FILE', '/run/secrets/db_password')) as f:
            password = f.read().strip()
    return psycopg2.connect(
        host=os.environ.get('DB_HOST', 'db'),
        port=os.environ.get('DB_PORT', '5432'),
        database=os.environ.get('DB_NAME', 'salariosdb'),
        user=os.environ.get('DB_USER', 'admin_salarios'),
        password=password,
    )


@app.template_filter('num')
def formato_numero(valor):
    if valor is None:
        return '-'
    return f'{valor:,.0f}'


def cargar_opciones():
    """Valores distintos para los desplegables de los formularios."""
    conn = get_db_connection()
    cur = conn.cursor()
    opciones = {}
    for clave, columna in (
        ('paises', 'country_name'),
        ('roles', 'role_family'),
        ('senioridad', 'seniority'),
        ('industrias', 'industry_category'),
        ('regiones', 'region_group'),
    ):
        cur.execute(f"SELECT DISTINCT {columna} FROM salarios WHERE {columna} <> '' ORDER BY 1")
        opciones[clave] = [fila[0] for fila in cur.fetchall()]
    cur.close()
    conn.close()
    return opciones


def obtener_filtros():
    """Filtros del formulario del buscador (también los usa el resumen)."""
    filtros = {
        'pais': request.args.get('pais', ''),
        'rol': request.args.get('rol', ''),
        'senioridad': request.args.get('senioridad', ''),
        'industria': request.args.get('industria', ''),
        'region': request.args.get('region', ''),
        'texto': request.args.get('texto', '').strip(),
        'orden': request.args.get('orden', 'salario_desc'),
    }
    if filtros['orden'] not in ORDENES:
        filtros['orden'] = 'salario_desc'
    return filtros


def montar_where(filtros):
    """Construye la parte WHERE de SQL según los filtros rellenos."""
    condiciones, parametros = [], []
    if filtros['pais']:
        condiciones.append('country_name = %s')
        parametros.append(filtros['pais'])
    if filtros['rol']:
        condiciones.append('role_family = %s')
        parametros.append(filtros['rol'])
    if filtros['senioridad']:
        condiciones.append('seniority = %s')
        parametros.append(filtros['senioridad'])
    if filtros['industria']:
        condiciones.append('industry_category = %s')
        parametros.append(filtros['industria'])
    if filtros['region']:
        condiciones.append('region_group = %s')
        parametros.append(filtros['region'])
    if filtros['texto']:
        condiciones.append('(job_title ILIKE %s OR company ILIKE %s)')
        parametros.extend([f"%{filtros['texto']}%", f"%{filtros['texto']}%"])
    where = ' WHERE ' + ' AND '.join(condiciones) if condiciones else ''
    return where, parametros


@app.route('/')
def buscar():
    filtros = obtener_filtros()
    where, parametros = montar_where(filtros)

    try:
        pagina = int(request.args.get('pagina', 1))
    except ValueError:
        pagina = 1

    orden_sql = {
        'salario_desc': 'salary_mid_usd DESC',
        'salario_asc': 'salary_mid_usd ASC',
        'reciente': 'posted_month DESC, salary_mid_usd DESC',
        'pais': 'country_name, salary_mid_usd DESC',
    }[filtros['orden']]

    try:
        opciones = cargar_opciones()
        conn = get_db_connection()
        cur = conn.cursor(cursor_factory=RealDictCursor)

        cur.execute('SELECT COUNT(*) AS n FROM salarios' + where, parametros)
        total = cur.fetchone()['n']

        paginas = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
        if pagina < 1:
            pagina = 1
        if pagina > paginas:
            pagina = paginas

        cur.execute(
            'SELECT posted_month, company, job_title, country_name, role_family, seniority, '
            'salary_min_usd, salary_mid_usd, salary_max_usd '
            'FROM salarios' + where +
            f' ORDER BY {orden_sql} LIMIT %s OFFSET %s',
            parametros + [PAGE_SIZE, (pagina - 1) * PAGE_SIZE],
        )
        filas = cur.fetchall()

        cur.close()
        conn.close()
    except Exception as error:
        return render_template('error.html', error=error), 500

    # Resumen con Ollama si se ha pulsado ese botón
    resumen_texto = None
    resumen_aviso = ''
    resumen_cache = False
    modelo = OLLAMA_MODEL
    if request.args.get('con_resumen') and total > 0:
        # Clave de Redis: la propia consulta SQL de los agregados, con sus parámetros
        consulta = (
            'SELECT COUNT(*), MIN(posted_month), MAX(posted_month), '
            'ROUND(AVG(salary_mid_usd)), '
            'ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY salary_mid_usd)), '
            'MIN(salary_mid_usd), MAX(salary_mid_usd) FROM salarios' + where
        )
        clave = 'resumen:' + consulta + '|' + str(parametros)
        try:
            instalado = modelo_instalado()     # solo al pedir resumen
            if instalado:
                modelo = instalado             # nombre real también en la caché
            resumen_texto = cache_leer(clave)
            if resumen_texto is not None:
                resumen_cache = True
            elif instalado is None:
                resumen_aviso = 'No hay ningún modelo disponible en Ollama.'
            else:
                datos = calcular_datos_resumen(where, parametros)
                resumen_texto = pedir_resumen_ollama(construir_prompt(filtros, datos), modelo)
                if resumen_texto:
                    cache_guardar(clave, resumen_texto)
            if not resumen_texto and not resumen_aviso:
                resumen_aviso = 'El modelo no ha devuelto texto.'
        except Exception as error:
            resumen_aviso = f'No se ha podido contactar con Ollama ({modelo}): {error}'

    return render_template(
        'index.html',
        opciones=opciones,
        filtros=filtros,
        ordenes=ORDENES,
        filas=filas,
        total=total,
        pagina=pagina,
        paginas=paginas,
        resumen=resumen_texto,
        resumen_aviso=resumen_aviso,
        modelo=modelo,
    )


@app.route('/comparar')
def comparar():
    opciones = cargar_opciones()
    paises = opciones['paises']

    pais_a = request.args.get('pais_a', 'Spain')
    pais_b = request.args.get('pais_b', 'United States')
    senioridad = request.args.get('senioridad', '')
    orden = request.args.get('orden', 'ofertas')

    if pais_a not in paises:
        pais_a = 'Spain' if 'Spain' in paises else paises[0]
    if pais_b not in paises:
        pais_b = 'United States' if 'United States' in paises else paises[-1]
    if orden not in ORDENES_COMPARAR:
        orden = 'ofertas'

    aviso = ''
    filas = []
    resumen_a = {'ofertas': 0, 'mediana': None}
    resumen_b = {'ofertas': 0, 'mediana': None}

    if pais_a == pais_b:
        aviso = 'Hay que elegir dos países distintos.'
    else:
        condiciones = ['country_name IN (%s, %s)']
        parametros = [pais_a, pais_b]
        if senioridad:
            condiciones.append('seniority = %s')
            parametros.append(senioridad)
        where = ' WHERE ' + ' AND '.join(condiciones)

        try:
            conn = get_db_connection()
            cur = conn.cursor(cursor_factory=RealDictCursor)

            # Resumen de cada país con los filtros aplicados
            cur.execute(
                'SELECT country_name, COUNT(*) AS ofertas, '
                'ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY salary_mid_usd)) AS mediana '
                'FROM salarios' + where + ' GROUP BY country_name',
                parametros,
            )
            resumen = {fila['country_name']: fila for fila in cur.fetchall()}
            resumen_a = resumen.get(pais_a) or resumen_a
            resumen_b = resumen.get(pais_b) or resumen_b

            # Los mismos roles en los dos países, uno al lado del otro
            cur.execute(
                'WITH datos AS ('
                '  SELECT role_family, country_name, salary_mid_usd'
                '  FROM salarios' + where + '),'
                'lado_a AS ('
                '  SELECT role_family, COUNT(*) AS ofertas,'
                '         ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY salary_mid_usd)) AS mediana'
                '  FROM datos WHERE country_name = %s GROUP BY role_family),'
                'lado_b AS ('
                '  SELECT role_family, COUNT(*) AS ofertas,'
                '         ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY salary_mid_usd)) AS mediana'
                '  FROM datos WHERE country_name = %s GROUP BY role_family) '
                'SELECT r.role_family AS rol,'
                '       COALESCE(a.ofertas, 0) AS ofertas_a, a.mediana AS mediana_a,'
                '       COALESCE(b.ofertas, 0) AS ofertas_b, b.mediana AS mediana_b '
                'FROM (SELECT DISTINCT role_family FROM datos) r '
                'LEFT JOIN lado_a a ON a.role_family = r.role_family '
                'LEFT JOIN lado_b b ON b.role_family = r.role_family '
                'ORDER BY COALESCE(a.ofertas, 0) + COALESCE(b.ofertas, 0) DESC, r.role_family',
                parametros + [pais_a, pais_b],
            )
            filas = cur.fetchall()

            cur.close()
            conn.close()
        except Exception as error:
            return render_template('error.html', error=error), 500

        # Diferencias y anchos de las barras (misma escala en toda la tabla)
        max_mediana = max([max(f['mediana_a'] or 0, f['mediana_b'] or 0) for f in filas] or [0])
        for fila in filas:
            med_a = fila['mediana_a']
            med_b = fila['mediana_b']
            fila['barra_a'] = int(med_a * 100 / max_mediana) if max_mediana and med_a else 0
            fila['barra_b'] = int(med_b * 100 / max_mediana) if max_mediana and med_b else 0
            if med_a and med_b:
                fila['delta'] = med_b - med_a
                fila['delta_txt'] = f'{med_b - med_a:+,.0f} USD'
                fila['pct_txt'] = f'{(med_b - med_a) * 100 / med_a:+,.0f} %'
            else:
                fila['delta'] = None
                fila['delta_txt'] = '-'
                fila['pct_txt'] = '-'

        if orden == 'delta':
            filas.sort(key=lambda f: abs(f['delta']) if f['delta'] is not None else -1, reverse=True)
        elif orden == 'rol':
            filas.sort(key=lambda f: f['rol'])

    return render_template(
        'comparar.html',
        opciones=opciones,
        pais_a=pais_a,
        pais_b=pais_b,
        senioridad=senioridad,
        orden=orden,
        ordenes=ORDENES_COMPARAR,
        aviso=aviso,
        filas=filas,
        resumen_a=resumen_a,
        resumen_b=resumen_b,
    )


def calcular_datos_resumen(where, parametros):
    """Cifras agregadas de la búsqueda que se pasan al modelo."""
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=RealDictCursor)

    cur.execute(
        'SELECT COUNT(*) AS total, MIN(posted_month) AS desde, MAX(posted_month) AS hasta, '
        'ROUND(AVG(salary_mid_usd)) AS media, '
        'ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY salary_mid_usd)) AS mediana, '
        'MIN(salary_mid_usd) AS minimo, MAX(salary_mid_usd) AS maximo '
        'FROM salarios' + where,
        parametros,
    )
    general = cur.fetchone()

    cur.execute(
        'SELECT country_name AS nombre, COUNT(*) AS ofertas, '
        'ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY salary_mid_usd)) AS mediana '
        'FROM salarios' + where +
        ' GROUP BY country_name ORDER BY ofertas DESC LIMIT 5',
        parametros,
    )
    paises = cur.fetchall()

    cur.execute(
        'SELECT role_family AS nombre, COUNT(*) AS ofertas, '
        'ROUND(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY salary_mid_usd)) AS mediana '
        'FROM salarios' + where +
        ' GROUP BY role_family ORDER BY ofertas DESC LIMIT 5',
        parametros,
    )
    roles = cur.fetchall()

    cur.close()
    conn.close()
    return {'general': general, 'paises': paises, 'roles': roles}


def construir_prompt(filtros, datos):
    """Instrucciones + cifras de la búsqueda, en texto compacto para el modelo."""
    g = datos['general']

    def entero(valor):
        return '-' if valor is None else f'{int(valor):,}'

    lineas = [
        f"Filtros: país {filtros['pais'] or '(todos)'}, rol {filtros['rol'] or '(todos)'}, "
        f"nivel {filtros['senioridad'] or '(todos)'}, industria {filtros['industria'] or '(todas)'}, "
        f"región {filtros['region'] or '(todas)'}, texto {filtros['texto'] or 'ninguno'}.",
        f"Total de ofertas: {g['total']} ({g['desde']} a {g['hasta']}).",
        f"Salario medio {entero(g['media'])} USD, mediana {entero(g['mediana'])} USD, "
        f"mínimo {entero(g['minimo'])} USD, máximo {entero(g['maximo'])} USD.",
        'Países con más ofertas: ' + ', '.join(
            f"{p['nombre']} {p['ofertas']} ofertas, mediana {entero(p['mediana'])} USD"
            for p in datos['paises']) + '.',
        'Roles con más ofertas: ' + ', '.join(
            f"{r['nombre']} {r['ofertas']} ofertas, mediana {entero(r['mediana'])} USD"
            for r in datos['roles']) + '.',
    ]
    instruccion = (
        'Eres analista de datos salariales. A partir de estas cifras escribe un párrafo '
        'de máximo 6 frases en español, sin listas ni formato markdown, indicando el '
        'volumen de ofertas, el nivel salarial típico y alguna diferencia relevante '
        'entre países o roles. No inventes datos que no aparezcan aquí.\n\n'
    )
    return instruccion + '\n'.join(lineas)

def modelo_instalado():
    """Modelo instalado en Ollama. None si no hay ninguno."""
    try:
        r = requests.get(f'{OLLAMA_URL}/api/tags', timeout=10)
        r.raise_for_status()
        modelos = r.json().get('models', [])
    except Exception:
        return None          # Ollama caído
    if not modelos:
        return None          # sin modelos descargados
    return modelos[0]['name']   

def pedir_resumen_ollama(prompt, modelo):
    """Llamada a la API de Ollama (sincroniza, sin streaming)."""
    respuesta = requests.post(
        f'{OLLAMA_URL}/api/chat',
        json={
            'model': modelo,
            'messages': [{'role': 'user', 'content': prompt}],
            'stream': False,
            'options': {'temperature': 0.3, 'num_predict': 256},
        },
        timeout=300,
    )
    respuesta.raise_for_status()
    return respuesta.json()['message']['content'].strip()

cache = redis.Redis.from_url(os.environ.get('REDIS_URL', 'redis://redis:6379'), decode_responses=True)

def cache_leer(clave):
    """None si no está o si Redis no responde"""
    try:
        return cache.get(clave)
    except Exception:
        return None


def cache_guardar(clave, texto):
    try:
        cache.set(clave, texto, ex=int(os.environ.get('CACHE_TTL', '86400')))
    except Exception:
        pass

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)
