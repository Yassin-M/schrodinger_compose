from flask import Flask
import psycopg2

app = Flask(__name__)

def get_db_connection():
    with open('/run/secrets/db_root_password', 'r') as file:
        password = file.read().strip()
        
    conn = psycopg2.connect(
        host="db",
        database="salariosdb",
        user="root",
        password=password
    )
    return conn

@app.route('/')
def index():
    try:
        conn = get_db_connection()
        cur = conn.cursor()
        
        cur.execute('SELECT company, job_title, country, salary_mid_usd FROM salarios_tech LIMIT 10;')
        filas = cur.fetchall()
        
        cur.close()
        conn.close()
        
        html = "<h2>Salarios Tech Globales</h2>"
        html += "<table border='1' cellpadding='5' style='border-collapse: collapse; font-family: Arial;'>"
        html += "<tr style='background-color: #f2f2f2;'><th>Empresa</th><th>Puesto</th><th>País</th><th>Salario Medio (USD)</th></tr>"
        
        for fila in filas:
            html += f"<tr><td>{fila[0]}</td><td>{fila[1]}</td><td>{fila[2]}</td><td>{fila[3]}</td></tr>"
            
        html += "</table>"
        return html
            
    except Exception as e:
        return f"<h1>Error de conexión:</h1><p>{str(e)}</p>"

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)
