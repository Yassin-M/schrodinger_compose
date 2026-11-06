import os

from flask import Flask, render_template, request
import psycopg2
from psycopg2.extras import RealDictCursor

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


def get_db_connection():
    password = os.environ.get('DB_PASSWORD')
    if not password:
        with open(os.environ.get('DB_PASSWORD_FILE', '/run/secrets/db_root_password')) as f:
            password = f.read().strip()
    return psycopg2.connect(
        host=os.environ.get('DB_HOST', 'db'),
        port=os.environ.get('DB_PORT', '5432'),
        database=os.environ.get('DB_NAME', 'salariosdb'),
        user=os.environ.get('DB_USER', 'root'),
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
        cur.execute(f"SELECT DISTINCT {columna} FROM salarios_tech WHERE {columna} <> '' ORDER BY 1")
        opciones[clave] = [fila[0] for fila in cur.fetchall()]
    cur.close()
    conn.close()
    return opciones


@app.route('/')
def buscar():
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

        cur.execute('SELECT COUNT(*) AS n FROM salarios_tech' + where, parametros)
        total = cur.fetchone()['n']

        paginas = max((total + PAGE_SIZE - 1) // PAGE_SIZE, 1)
        if pagina < 1:
            pagina = 1
        if pagina > paginas:
            pagina = paginas

        cur.execute(
            'SELECT posted_month, company, job_title, country_name, role_family, seniority, '
            'salary_min_usd, salary_mid_usd, salary_max_usd '
            'FROM salarios_tech' + where +
            f' ORDER BY {orden_sql} LIMIT %s OFFSET %s',
            parametros + [PAGE_SIZE, (pagina - 1) * PAGE_SIZE],
        )
        filas = cur.fetchall()

        cur.close()
        conn.close()
    except Exception as error:
        return render_template('error.html', error=error), 500

    return render_template(
        'index.html',
        opciones=opciones,
        filtros=filtros,
        ordenes=ORDENES,
        filas=filas,
        total=total,
        pagina=pagina,
        paginas=paginas,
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
                'FROM salarios_tech' + where + ' GROUP BY country_name',
                parametros,
            )
            resumen = {fila['country_name']: fila for fila in cur.fetchall()}
            resumen_a = resumen.get(pais_a) or resumen_a
            resumen_b = resumen.get(pais_b) or resumen_b

            # Los mismos roles en los dos países, uno al lado del otro
            cur.execute(
                'WITH datos AS ('
                '  SELECT role_family, country_name, salary_mid_usd'
                '  FROM salarios_tech' + where + '),'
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


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)
