psql  postgresql://lavender:lavender@localhost:5432/postgres -c "drop database asva_site;" -c "create database asva_site;"
python manage.py makemigrations
python manage.py migrate
