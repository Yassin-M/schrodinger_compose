FROM postgres:17
COPY init.sql /docker-entrypoint-initdb.d/
COPY skill_salary_percentiles_global_sample.csv /docker-entrypoint-initdb.d/
