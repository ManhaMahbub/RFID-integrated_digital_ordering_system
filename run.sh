#!/usr/bin/env bash
# run.sh - bootstrap environment, apply migrations, seed demo data, and run server
set -e

if [ ! -d ".venv" ]; then
    echo "Creating virtual environment..."
    python3 -m venv .venv || python -m venv .venv
fi

if [ -f ".venv/bin/activate" ]; then
    source .venv/bin/activate
elif [ -f ".venv/Scripts/activate" ]; then
    source .venv/Scripts/activate
fi

echo "Installing requirements..."
pip install -r requirements.txt

echo "Running migrations..."
python manage.py migrate

echo "Seeding demo data..."
python manage.py seed_demo

echo "Running tests..."
python manage.py test

echo "Starting development server on http://127.0.0.1:8000..."
python manage.py runserver 0.0.0.0:8000
