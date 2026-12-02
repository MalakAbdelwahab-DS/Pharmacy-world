# Pharmacy World

Bilingual (Arabic / English) medicine information website for Pharmacy World, Jordan.

## Structure

| Folder | What's in it |
|---|---|
| `backend/` | FastAPI API, database schema, import script |
| `frontend/` | Next.js website (static export, English and Arabic) |
| `backend/db/` | Database migrations (numbered SQL files) |
| `.github/workflows/` | CI/CD pipeline |
| `data/sample/` | Sample medicine spreadsheet |
| `docs/` | Data report: what the data is missing |

## Run it locally

You need Docker Desktop, Python 3.11+ and Poetry (`pipx install poetry`).

```bash
# 1. Start the database
docker compose up -d

# 2. Install the backend packages (the virtual environment goes in backend/.venv)
cd backend
poetry config virtualenvs.in-project true
poetry install

# 3. Create or update the tables
DATABASE_URL=postgresql://pharmacy:pharmacy@localhost:5432/pharmacy poetry run python scripts/migrate.py

# 4. Import the sample data and write docs/data_report.md
poetry run python scripts/import_sample.py ../data/sample/pharmacy_world_drug_data.xlsx \
  --db postgresql://pharmacy:pharmacy@localhost:5432/pharmacy

# 5. Run the tests
poetry run pytest

# 6. Start the API, then open http://localhost:8000/docs
poetry run uvicorn app.main:app --reload
```

Frontend, in a second terminal:

```bash
cd frontend
npm install
npm run dev        # http://localhost:3000/en
```

To change the database, add a new numbered file in `backend/db/` (for example `003_users.sql`). Never edit a file that was already applied.

## Import the full product sheet

Dr. Sakher's sheet ("Pharmacy World Product Sheets", prefilled from Jordan AMS data) is **not in git**:
put it in `data/full/` (ignored) and run

```bash
poetry run python scripts/import_products.py ../data/full/product_sheet.xlsx --db $DATABASE_URL
```

- Writes `data/full/report.md` (what is filled, what is missing) and `data/full/issues.csv` (every problem with
  its Excel row number, for the pharmacists).
- Only complete rows are loaded: an ingredient, a strength for every ingredient, a dosage form and a pack size.
  The rest wait until they are filled. Running it again updates rows instead of duplicating them.
- Leaflet text is published only when the Leaflet row has Checked By and Checked At.
- "AMS average JD per pack" is stored for internal use and never shown as a price.
- Do not load it into the development database (public website) until the AMS data licence is confirmed.

## Arabic names and text

Nobody types Arabic by hand.

- **List values** (dosage form, route, release type, Rx status, status, units) use the fixed terms in
  `backend/app/glossary.json`. A pharmacist should review that file.
- **Names** (brands, ingredients, manufacturers): `scripts/translate_names.py` transliterates the ones without
  Arabic, using Claude (`TRANSLATE_MODEL`, default `claude-sonnet-5-5`). Each name is translated once and kept in the
  `translations` table; a `manual` row always wins. Without `--run` it only counts.
  ```bash
  poetry run python scripts/translate_names.py --db $DATABASE_URL                 # count
  poetry run python scripts/translate_names.py --db $DATABASE_URL --run --limit 50 # small test batch
  ```
- **Leaflet text**: `app.arabic.translate_text()` translates one field with the glossary terms. It is rejected if
  a number goes missing or appears from nowhere. Used by the leaflet tool once it is decided.

## API

| Endpoint | What it returns |
|---|---|
| `GET /medicines/search?q=` | Results by trade name or ingredient, typo-tolerant, sponsored first (max 2), plus `did_you_mean` when nothing matches |
| `GET /medicines/{id}` | Medicine with packs (public price, price per unit, VAT flag) and clinical sections |
| `GET /medicines/{id}/alternatives` | `same_medicine` sorted by price per unit (with `lower_price`), and `similar` medicines |
| `GET /categories`, `GET /categories/{name}` | Categories (therapeutic classes for now) and their medicines |
| `GET /ingredients?letter=` | Ingredients A–Z |
| `GET /brands?letter=&country=`, `GET /brands/countries` | Brands A–Z with the country filter |

## Data rules

- A **product** is one trade name + strength + form + manufacturer. A **pack** is one pack size with its public price.
- Running the import again updates rows instead of duplicating them.
- `priority` is for paid placement: a higher number ranks higher, at most 2 sponsored items go on top and each is labelled. The rules live in `backend/app/ordering.py`.
- "Same medicine" alternatives are always sorted by price, never by priority.

## Deployment (environment: development)

| Part | Where | URL |
|---|---|---|
| Website | GitHub Pages | https://malakabdelwahab-ds.github.io/pharmacy-world/ |
| API | Render (free) | set in the `API_URL` variable |
| Database | Neon (free) | private |

`.github/workflows/ci-cd.yml` runs on every pull request (tests and build) and on every push to `main`
(tests, build, then deploy). Deploy order: database migrations → backend on Render → website on GitHub Pages.
The Render free plan sleeps after 15 minutes without visitors; the first request after that takes 30–50 seconds.

### One-time setup

1. **Repo public** (needed for GitHub Pages on a free account): Settings → General → Danger zone → Change visibility.
2. **Pages**: Settings → Pages → Source: **GitHub Actions**.
3. **Neon**: create a project (region Frankfurt), copy the connection string.
4. **Render**: New → Blueprint → pick this repo (it reads `render.yaml`). Paste the Neon connection string as `DATABASE_URL`.
   Then in the service: Settings → Deploy hook → copy the URL. Note the service URL (`https://….onrender.com`).
5. **GitHub environment**: Settings → Environments → New environment `development`, then add:
   - Secret `DATABASE_URL`: the Neon connection string
   - Secret `RENDER_DEPLOY_HOOK`: the Render deploy hook URL
   - Variable `API_URL`: the Render service URL, without a trailing slash
6. Actions → CI/CD → Run workflow.
