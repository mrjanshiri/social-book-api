"""
Shared test helpers (place at: apps/core/tests/helpers.py).
Keep this file small and boring.
Import from here instead of copying make_user / make_book around.
"""
import itertools

from django.contrib.auth import get_user_model

User = get_user_model()

PASSWORD = 'S3cure-pass!'
_isbn_counter = itertools.count(1)


def make_user(username='alice_01', **extra):
    return User.objects.create_user(
        username=username,
        email=f'{username}@example.com',
        password=PASSWORD,
        **extra,
    )


def make_book(title, author=None, publisher=None, categories=(), date='2000-01-01',
              rating=0.0, **extra):
    """
    Create a Book. If author is omitted a default Frank Herbert is used
    (handy for shelf/review tests that don't care about the author).
    """
    from apps.catalog.models import Author, Book

    if author is None:
        author, _ = Author.objects.get_or_create(name='Frank Herbert')

    book = Book.objects.create(
        title=title,
        publisher=publisher,
        publication_date=date,
        isbn=f'97800000{next(_isbn_counter):05d}',
        pages=300,
        average_rating=rating,
        **extra,
    )
    book.authors.add(author)
    if categories:
        book.categories.set(categories)
    return book