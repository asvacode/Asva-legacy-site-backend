#!/bin/bash
# exit on error
set -o errexit

cleanup(){
    rm -f contacts.xlsx 
}
trap cleanup EXIT

# download the existing members seed file
wget -O contacts.xlsx https://ra4i4sotvn.ufs.sh/f/ACEo6xVQ8OfTvTqMa4nByNFzG7Ug3q85RZduQePsOpTfV9A2

pip install -r requirements.txt
python manage.py collectstatic --noinput
python manage.py migrate
python manage.py seed_admin
python manage.py import_existing_members --file contacts.xlsx