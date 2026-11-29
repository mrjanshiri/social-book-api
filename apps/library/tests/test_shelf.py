import itertools
from unittest import mock

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.catalog.models import Author, Book
from apps.library.models import Shelf
from apps.library.serializers import ShelfSerializer

User = get_user_model()

# Assumes backend/urls.py mounts apps.library.urls under api/.
SHELF_URL = '/api/shelf/'
PASSWORD = 'S3cure-pass!'

_isbn_counter = itertools.count(1)


def make_user(username='alice_01', **extra):
    return User.objects.create_user(
        username=username, email=f'{username}@example.com', password=PASSWORD, **extra
    )


def make_book(title='Dune'):
    # The ORM doesn't run the serializer's ISBN check, so any unique
    # 13-character string is enough here.
    author, _ = Author.objects.get_or_create(name='Frank Herbert')
    return Book.objects.create(
        title=title,
        author=author,
        publication_date='1965-08-01',
        isbn=f'97800000{next(_isbn_counter):05d}',
        pages=412,
    )


def make_shelf(user, book, **extra):
    return Shelf.objects.create(user=user, book=book, **extra)


class ShelfCreateTests(APITestCase):
    """A logged-in user ("alice_01") adding books to her own shelf."""

    def setUp(self):
        self.user = make_user()
        self.book = make_book()
        self.client.force_authenticate(user=self.user)

    def add(self, **payload):
        payload.setdefault('book_id', self.book.id)
        return self.client.post(SHELF_URL, payload, format='json')

    def test_authenticated_user_can_add_book(self):
        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        shelf = Shelf.objects.get()
        self.assertEqual(shelf.user, self.user)
        self.assertEqual(shelf.book, self.book)

    def test_anonymous_cannot_add_book(self):
        self.client.force_authenticate(user=None)

        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(Shelf.objects.count(), 0)

    def test_status_defaults_to_to_read(self):
        response = self.add()

        self.assertEqual(response.data['status'], Shelf.STATUS_TO_READ)
        self.assertEqual(Shelf.objects.get().status, Shelf.STATUS_TO_READ)

    def test_response_shows_note_to_owner(self):
        response = self.add(note='Read it on the train')

        self.assertEqual(response.data['note'], 'Read it on the train')

    def test_user_field_in_body_is_ignored(self):
        other = make_user('bob_02')

        response = self.add(user=other.id)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Shelf.objects.get().user, self.user)
        self.assertEqual(response.data['user'], self.user.id)

    def test_read_only_fields_in_body_are_ignored(self):
        # Status "finished" so the server actually fills in finished_at;
        # that way a client-supplied value would show up if it was accepted.
        before = timezone.now()

        response = self.add(
            status=Shelf.STATUS_FINISHED,
            added_at='2000-01-01T00:00:00Z',
            finished_at='2000-01-01T00:00:00Z',
        )

        after = timezone.now()
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        shelf = Shelf.objects.get()
        self.assertTrue(before <= shelf.added_at <= after)
        self.assertTrue(before <= shelf.finished_at <= after)

    def test_create_with_finished_status_sets_finished_at(self):
        response = self.add(status=Shelf.STATUS_FINISHED)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsNotNone(response.data['finished_at'])
        self.assertIsNotNone(Shelf.objects.get().finished_at)

    def test_duplicate_book_is_rejected(self):
        make_shelf(self.user, self.book)

        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('book_id', response.data)
        self.assertEqual(Shelf.objects.count(), 1)

    def test_two_users_can_add_the_same_book(self):
        make_shelf(make_user('bob_02'), self.book)

        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Shelf.objects.filter(book=self.book).count(), 2)

    def test_missing_book_id_is_rejected(self):
        response = self.client.post(SHELF_URL, {'note': 'no book'}, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('book_id', response.data)
        self.assertEqual(Shelf.objects.count(), 0)

    def test_nonexistent_book_id_is_rejected(self):
        response = self.add(book_id=999999)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('book_id', response.data)
        self.assertEqual(Shelf.objects.count(), 0)

    def test_invalid_status_value_is_rejected(self):
        response = self.add(status='bogus')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('status', response.data)
        self.assertEqual(Shelf.objects.count(), 0)

    def test_race_on_duplicate_returns_400_not_500(self):
        # Simulates two requests racing: our request passes the "already on
        # your shelf?" check, then the other request commits its row before
        # our INSERT runs. The DB constraint fires, and perform_create has to
        # turn that into a clean 400 instead of letting it surface as a 500.
        original_validate = ShelfSerializer.validate

        def validate_then_lose_the_race(serializer, attrs):
            result = original_validate(serializer, attrs)
            make_shelf(self.user, self.book)
            return result

        with mock.patch.object(ShelfSerializer, 'validate', validate_then_lose_the_race):
            response = self.add()

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('book_id', response.data)
        self.assertEqual(Shelf.objects.count(), 1)