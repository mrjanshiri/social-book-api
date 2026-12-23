# Social Book Platform API

The backend of a social platform for book readers, built with Django and Django REST Framework.

Readers can browse a catalog of books, keep track of what they want to read, are reading
or have finished, and share their opinion through ratings and reviews. Each shelf entry can
be public or private and can hold a personal note that only its owner sees. Staff members
manage the catalog of books, authors, publishers and categories.

Following other readers and joining book clubs are planned for later.

## Features

- **Authentication:** signup and JWT authentication (SimpleJWT), plus a personal profile with a picture.
- **Catalog:** books, authors, publishers and categories, with filtering, ISBN-10/13 validation
  and lists of the most reviewed, most shelved and top rated books.
- **Reviews:** one review per user per book; each book’s average rating stays up to date.
- **Shelves:** `to-read`, `reading` and `finished` statuses, private entries and owner-only notes.
- **API docs:** OpenAPI schema and Swagger UI.

## Tech Stack

Python 3.12+, Django 6.1, Django REST Framework, SimpleJWT, django-filter,
drf-spectacular, PostgreSQL 17 (run with Docker in development).

## Project Structure

```text
apps/
├── users/     # signup, profile, user administration
├── catalog/   # books, authors, publishers, categories
├── reviews/   # reviews and ratings
├── library/   # reading shelves
└── core/      # shared permissions
backend/
└── settings/  # base.py, dev.py, prod.py
```

## Getting Started

You need Python 3.12+, Git and Docker.

### 1. Clone and install

```bash
git clone https://github.com/mrjanshiri/social-book-api.git
cd social-book-api
python -m venv venv
```

Activate the virtual environment with `venv\Scripts\activate` (Windows) or
`source venv/bin/activate` (macOS / Linux), then install the dependencies:

```bash
pip install -r requirements.txt
```

### 2. Start PostgreSQL

```bash
docker run --name social-book-postgres -e POSTGRES_USER=bookuser -e POSTGRES_PASSWORD=change-me -e POSTGRES_DB=social_book_db -p 5432:5432 -v social_book_data:/var/lib/postgresql/data -d postgres:17
```

### 3. Configure the environment

Create a `.env` file next to `manage.py`:

```env
SECRET_KEY=your-secret-key
DEBUG=True
DJANGO_SETTINGS_MODULE=backend.settings.dev
DB_NAME=social_book_db
DB_USER=bookuser
DB_PASSWORD=change-me
DB_HOST=localhost
DB_PORT=5432
```

### 4. Run

```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

## API Documentation

With the server running:

- Swagger UI: <http://127.0.0.1:8000/api/docs/>
- OpenAPI schema: <http://127.0.0.1:8000/api/schema/>

| Area | Base path | Access |
|---|---|---|
| Authentication and users | `/api/auth/` | Depends on the endpoint |
| Books | `/api/books/` | Public read, staff write |
| Reviews | `/api/reviews/` | Public read; authors edit, authors or staff delete |
| Shelves | `/api/shelf/` | Public entries are readable; only the owner can change them |

Protected endpoints expect the header `Authorization: Bearer <access token>`.

## Running Tests

```bash
python manage.py test
```

To test a single app:

```bash
python manage.py test apps.library
```

## Design Decisions

- **Shelves belong to their owner.** Even staff cannot edit another user’s shelf or read their notes.
- **Built-in roles.** `is_staff` and `is_superuser` replace a custom role field.
- **One deliberate signal.** `Book.average_rating` depends on review rows that can disappear
  through cascade deletes, so reviews use `post_save` and `post_delete`.
- **No commerce.** Carts, orders and payments are intentionally out of scope.

## Roadmap

- Adding books by ISBN from an external books API
- Following readers, review comments and likes
- Discovery: search, trending and recommendations
- Book clubs, notifications and an activity feed