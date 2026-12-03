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


def detail_url(book):
    return f'{SHELF_URL}{book.id}/'


class ShelfVisibilityTests(APITestCase):
    """
    Alice owns one public and one private item. Everyone else (a guest, a
    regular user, staff, a superuser) tries to look at her shelf.
    """

    def setUp(self):
        self.alice = make_user('alice_01')
        self.bob = make_user('bob_02')
        self.staff = make_user('staff_03', is_staff=True)
        self.superuser = make_user('root_04', is_staff=True, is_superuser=True)
        self.public_book = make_book('Public Book')
        self.private_book = make_book('Private Book')
        self.public_item = make_shelf(
            self.alice, self.public_book, note='alice public note'
        )
        self.private_item = make_shelf(
            self.alice, self.private_book, note='alice private note', is_private=True
        )

    def login(self, user):
        self.client.force_authenticate(user=user)

    def list_shelf(self, **params):
        return self.client.get(SHELF_URL, params)

    def book_ids(self, response):
        return [item['book']['id'] for item in response.data['results']]

    # --- guests -----------------------------------------------------------

    def test_anonymous_without_user_param_gets_400(self):
        response = self.list_shelf()

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('detail', response.data)

    def test_anonymous_sees_only_public_items_with_user_param(self):
        response = self.list_shelf(user=self.alice.id)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.book_ids(response), [self.public_book.id])

    def test_anonymous_detail_without_user_param_gets_400(self):
        response = self.client.get(detail_url(self.public_book))

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    # --- the owner --------------------------------------------------------

    def test_owner_list_shows_own_items_including_private(self):
        self.login(self.alice)

        response = self.list_shelf()

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertCountEqual(
            self.book_ids(response), [self.public_book.id, self.private_book.id]
        )

    def test_owner_sees_private_items_with_own_user_param_too(self):
        self.login(self.alice)

        response = self.list_shelf(user=self.alice.id)

        self.assertCountEqual(
            self.book_ids(response), [self.public_book.id, self.private_book.id]
        )

    def test_owner_can_open_own_private_item(self):
        self.login(self.alice)

        response = self.client.get(detail_url(self.private_book))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['book']['id'], self.private_book.id)

    def test_note_visible_to_owner(self):
        self.login(self.alice)

        response = self.client.get(detail_url(self.public_book))

        self.assertEqual(response.data['note'], 'alice public note')

    def test_list_without_param_never_shows_other_users_items(self):
        bobs_book = make_book('Bobs Book')
        make_shelf(self.bob, bobs_book)
        self.login(self.bob)

        response = self.list_shelf()

        self.assertEqual(self.book_ids(response), [bobs_book.id])

    # --- other users ------------------------------------------------------

    def test_other_user_sees_only_public_items(self):
        self.login(self.bob)

        response = self.list_shelf(user=self.alice.id)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.book_ids(response), [self.public_book.id])

    def test_detail_of_other_users_item_needs_user_param(self):
        self.login(self.bob)

        without_param = self.client.get(detail_url(self.public_book))
        with_param = self.client.get(
            detail_url(self.public_book), {'user': self.alice.id}
        )

        # Without ?user= the lookup runs inside Bob's own shelf, so nothing matches.
        self.assertEqual(without_param.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(with_param.status_code, status.HTTP_200_OK)

    def test_detail_of_private_item_is_404_for_everyone_else(self):
        viewers = {
            'anonymous': None,
            'regular user': self.bob,
            'staff': self.staff,
            'superuser': self.superuser,
        }
        for label, viewer in viewers.items():
            with self.subTest(viewer=label):
                self.client.force_authenticate(user=viewer)

                response = self.client.get(
                    detail_url(self.private_book), {'user': self.alice.id}
                )

                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- staff and superuser: no special treatment -------------------------

    def test_private_items_hidden_from_staff_and_superuser(self):
        for label, viewer in (('staff', self.staff), ('superuser', self.superuser)):
            with self.subTest(viewer=label):
                self.login(viewer)

                response = self.list_shelf(user=self.alice.id)

                self.assertEqual(self.book_ids(response), [self.public_book.id])

    def test_staff_without_param_sees_only_own_shelf(self):
        staff_book = make_book('Staff Book')
        make_shelf(self.staff, staff_book)
        self.login(self.staff)

        response = self.list_shelf()

        self.assertEqual(self.book_ids(response), [staff_book.id])

    # --- the note field ---------------------------------------------------

    def assert_note_hidden_everywhere(self, viewer_label):
        # Both the list and the detail view must leave the note out.
        listing = self.list_shelf(user=self.alice.id)
        detail = self.client.get(
            detail_url(self.public_book), {'user': self.alice.id}
        )

        self.assertEqual(listing.status_code, status.HTTP_200_OK)
        self.assertEqual(detail.status_code, status.HTTP_200_OK)
        for item in listing.data['results']:
            self.assertNotIn('note', item, viewer_label)
        self.assertNotIn('note', detail.data, viewer_label)

    def test_note_hidden_from_anonymous(self):
        self.assert_note_hidden_everywhere('anonymous')

    def test_note_hidden_from_other_users(self):
        self.login(self.bob)

        self.assert_note_hidden_everywhere('regular user')

    def test_note_hidden_from_staff(self):
        for label, viewer in (('staff', self.staff), ('superuser', self.superuser)):
            with self.subTest(viewer=label):
                self.login(viewer)

                self.assert_note_hidden_everywhere(label)

    # --- response shape ---------------------------------------------------

    def test_response_includes_nested_book_id(self):
        response = self.list_shelf(user=self.alice.id)

        item = response.data['results'][0]
        self.assertEqual(item['book']['id'], self.public_book.id)
        # book_id is write-only: it must not be echoed back.
        self.assertNotIn('book_id', item)

    def test_user_field_is_numeric_id(self):
        response = self.list_shelf(user=self.alice.id)

        self.assertEqual(response.data['results'][0]['user'], self.alice.id)

    # --- ?status= filter --------------------------------------------------

    def test_status_filter_returns_matching_items(self):
        reading_book = make_book('Reading Book')
        finished_book = make_book('Finished Book')
        make_shelf(self.alice, reading_book, status=Shelf.STATUS_READING)
        make_shelf(self.alice, finished_book, status=Shelf.STATUS_FINISHED)
        self.login(self.alice)
        expected = {
            Shelf.STATUS_TO_READ: [self.public_book.id, self.private_book.id],
            Shelf.STATUS_READING: [reading_book.id],
            Shelf.STATUS_FINISHED: [finished_book.id],
        }
        for shelf_status, book_ids in expected.items():
            with self.subTest(status=shelf_status):
                response = self.list_shelf(status=shelf_status)

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertCountEqual(self.book_ids(response), book_ids)

    def test_status_filter_does_not_reveal_private_items(self):
        # Alice's private item is "to_read"; filtering by that status as
        # someone else must still leave it out.
        response = self.client.get(
            SHELF_URL, {'user': self.alice.id, 'status': Shelf.STATUS_TO_READ}
        )

        self.assertEqual(self.book_ids(response), [self.public_book.id])

    def test_invalid_status_filter_returns_400(self):
        self.login(self.alice)
        for bad_status in ('Reading', 'redaing', 'bogus', 'to-read'):
            with self.subTest(status=bad_status):
                response = self.list_shelf(status=bad_status)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn('status', response.data)

    # --- ?user= filter ----------------------------------------------------

    def test_non_integer_user_param_returns_400(self):
        for bad_user in ('abc', '1.5', '5x'):
            for label, viewer in (('anonymous', None), ('logged in', self.alice)):
                with self.subTest(user=bad_user, viewer=label):
                    self.client.force_authenticate(user=viewer)

                    response = self.list_shelf(user=bad_user)

                    self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                    self.assertIn('user', response.data)

    def test_unknown_user_id_returns_empty_list(self):
        response = self.list_shelf(user=999999)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['results'], [])