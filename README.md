# Fuel Price Monitor

![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-3.1-000000?logo=flask&logoColor=white)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-ORM-D71F00)
![Automation](https://img.shields.io/badge/Automation-Email%20%2B%20Scheduler-2563EB)
![Status](https://img.shields.io/badge/Public%20version-Sanitized-brightgreen)

Fuel Price Monitor is a Flask application for automating fuel price monitoring from supplier emails, normalizing extracted prices, comparing current offers, tracking stock levels and supporting delivery planning.

This project is part of my engineering portfolio. The real application is currently used by a company, so this public repository is intentionally sanitized: it does not include real prices, supplier emails, credentials, logs, databases, customer/order data, routes or deployment secrets.

## What It Does

- Reads supplier email inboxes through IMAP with scheduled background checks.
- Parses heterogeneous email formats with provider-specific extractors and generic fallback logic.
- Uses an optional Gemini extraction fallback when deterministic parsing cannot recover a valid price table.
- Stores normalized prices, suppliers, tank levels, email checks and delivery entities with SQLAlchemy.
- Provides a web dashboard for current prices, price history, manual entries, supplier management and email traceability.
- Includes delivery-order import, geocoding helpers, route planning constraints and Google Maps route links.
- Supports office-style deployment with local SQLite or PostgreSQL-compatible `DATABASE_URL`.

## Architecture

```mermaid
flowchart LR
    A["Supplier inbox"] --> B["IMAP reader"]
    B --> C["Email classifier"]
    C --> D["Deterministic extractors"]
    C --> E["AI fallback extractor"]
    D --> F["Normalization layer"]
    E --> F
    F --> G["SQLAlchemy models"]
    G --> H["Flask dashboard"]
    G --> I["History and exports"]
    G --> J["Delivery routing tools"]
```

## Repository Scope

Included:

- Core Flask app, models, templates and static assets.
- Email processing and price extraction code.
- Delivery import, geocoding and routing modules.
- Unit tests for routing/geocoding behavior.
- Safe example configuration in `.env.example`.

Excluded:

- Real `.env` files and production secrets.
- Real `.eml` emails, attachments, logs and local databases.
- Company-specific deployment handoff notes.
- Real customer/order, stock, route and price datasets.

## Tech Stack

- Python 3.12
- Flask
- SQLAlchemy
- APScheduler
- SQLite / PostgreSQL-compatible deployments
- OpenPyXL, PyPDF2 and BeautifulSoup for attachment/text extraction
- Optional Google Gemini API fallback
- Docker and Gunicorn support

## Local Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
python -c "from werkzeug.security import generate_password_hash; print(generate_password_hash('change-me'))"
python app.py
```

Fill `.env` with local development values only. Do not put real production credentials or company data in this repository.

## Validation

Useful checks before publishing changes:

```powershell
python -m compileall .
python -m unittest discover -s tests
git diff --check
```

## Portfolio Notes

This project is a good example of production-oriented automation:

- It converts messy operational emails into structured business data.
- It combines deterministic parsing with AI fallback only where it adds value.
- It includes defensive web-app concerns such as login protection, CSRF checks, lockouts and security headers.
- It shows practical deployment thinking for an office environment where reliability matters more than novelty.

## Author

Built by [Hector Bartolome Chapado](https://www.linkedin.com/in/infohbc/) as a real-world software automation project.

More projects: [github.com/hector-bartolome-chapado](https://github.com/hector-bartolome-chapado)
