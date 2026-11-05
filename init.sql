
CREATE TABLE IF NOT EXISTS salarios_tech (
    posting_id VARCHAR(50),
    posted_month VARCHAR(20),
    country VARCHAR(10),
    country_name VARCHAR(100),
    region_group VARCHAR(100),
    company VARCHAR(255),
    company_domain VARCHAR(255),
    job_title VARCHAR(255),
    role_family VARCHAR(100),
    seniority VARCHAR(50),
    industry_category VARCHAR(100),
    skills TEXT,
    currency VARCHAR(10),
    salary_mid_local NUMERIC,
    salary_min_usd NUMERIC,
    salary_max_usd NUMERIC,
    salary_mid_usd NUMERIC,
    fliar_profile_url TEXT
);

COPY salarios_tech(
    posting_id, posted_month, country, country_name, region_group, 
    company, company_domain, job_title, role_family, seniority, 
    industry_category, skills, currency, salary_mid_local, 
    salary_min_usd, salary_max_usd, salary_mid_usd, fliar_profile_url
) 
FROM '/docker-entrypoint-initdb.d/skill_salary_percentiles_global_sample.csv' 
DELIMITER ',' 
CSV HEADER;
