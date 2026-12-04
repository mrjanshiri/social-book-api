import itertools
from unittest import mock
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.catalog.models import Author, Book, Category, Publisher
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


def detail_url(book):
    return f'{SHELF_URL}{book.id}/'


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


    def test_item_can_be_created_private(self):
        response = self.add(is_private=True)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(Shelf.objects.get().is_private)
        # Another user must not see it.
        self.client.force_authenticate(user=make_user('bob_02'))
        listing = self.client.get(SHELF_URL, {'user': self.user.id})
        self.assertEqual(listing.data['results'], [])


class ShelfTestCase(APITestCase):
    """
    Shared starting point: Alice owns one public and one private item
    (both with a note). Bob, a staff user and a superuser are the "others".
    Nobody is logged in until a test calls login().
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


class ShelfVisibilityTests(ShelfTestCase):
    """
    Everyone else (a guest, a regular user, staff, a superuser) tries to
    look at Alice's shelf.
    """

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
        # The total must not count the private item either.
        self.assertEqual(response.data['count'], 1)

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
        self.assertEqual(response.data['count'], 2)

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
        self.assertEqual(response.data['count'], 1)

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
                self.assertEqual(response.data['count'], 1)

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

    def test_note_hidden_when_serializer_has_no_request(self):
        # Every API call hands the serializer its request, so the tests above
        # never reach this path. Code that builds the serializer by hand might
        # not: with nobody to compare against, the note must stay hidden.
        data = ShelfSerializer(self.public_item).data

        self.assertNotIn('note', data)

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
        self.assertEqual(response.data['count'], 1)

    def test_invalid_status_filter_returns_400(self):
        self.login(self.alice)
        for bad_status in ('Reading', 'redaing', 'bogus', 'to-read'):
            with self.subTest(status=bad_status):
                response = self.list_shelf(status=bad_status)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn('status', response.data)

    # --- number of queries ------------------------------------------------

    def test_list_query_count_does_not_grow_with_item_count(self):
        # Each item shows its book, author, publisher and categories. Without
        # select_related/prefetch_related every extra item would add queries.
        publisher = Publisher.objects.create(name='Penguin')
        category = Category.objects.create(name='Sci-Fi')

        def add_items(count):
            for number in range(count):
                book = make_book(f'Extra Book {number}')
                book.publisher = publisher
                book.save()
                book.categories.add(category)
                make_shelf(self.alice, book)

        def count_queries():
            with CaptureQueriesContext(connection) as queries:
                response = self.list_shelf(user=self.alice.id)
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            return len(queries), len(response.data['results'])

        add_items(1)
        few_queries, few_items = count_queries()
        add_items(3)
        many_queries, many_items = count_queries()

        # Guard: the second page really did show more items than the first.
        self.assertGreater(many_items, few_items)
        self.assertEqual(many_queries, few_queries)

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


class ShelfWriteTests(ShelfTestCase):
    """
    Changing and deleting shelf items. Alice's owner-only rules are checked
    against everyone else trying to touch them.
    """

    def send(self, method, book, data=None, **params):
        url = detail_url(book)
        if params:
            url += '?' + urlencode(params)
        if method == 'delete':
            return self.client.delete(url)
        return getattr(self.client, method)(url, data or {}, format='json')

    def snapshot(self, item):
        # Everything a write could change; None once the row is gone.
        return (
            Shelf.objects.filter(pk=item.pk)
            .values_list('user_id', 'book_id', 'note', 'status', 'is_private', 'finished_at')
            .first()
        )

    def assert_alices_items_untouched(self, label=''):
        self.assertEqual(self.snapshot(self.public_item), self.public_before, label)
        self.assertEqual(self.snapshot(self.private_item), self.private_before, label)

    def assert_write_blocked(self):
        """Whoever is logged in right now must not be able to touch Alice's items."""
        self.public_before = self.snapshot(self.public_item)
        self.private_before = self.snapshot(self.private_item)
        cases = [
            # (case, book, query params, expected status)
            # Without ?user= the lookup runs in the caller's own shelf: no match.
            ('no ?user=', self.public_book, {}, status.HTTP_404_NOT_FOUND),
            # With ?user= the public item is found, then permission refuses.
            ('?user= on public item', self.public_book,
             {'user': self.alice.id}, status.HTTP_403_FORBIDDEN),
            # A private item is never found, so its existence isn't revealed.
            ('?user= on private item', self.private_book,
             {'user': self.alice.id}, status.HTTP_404_NOT_FOUND),
        ]
        for method in ('patch', 'delete'):
            for case, book, params, expected in cases:
                with self.subTest(method=method, case=case):
                    response = self.send(method, book, {'note': 'hacked'}, **params)

                    self.assertEqual(response.status_code, expected)
                    self.assert_alices_items_untouched()

    # --- the owner --------------------------------------------------------

    def test_owner_can_patch_note_status_and_privacy(self):
        self.login(self.alice)

        response = self.send(
            'patch', self.public_book,
            {'note': 'changed', 'status': Shelf.STATUS_READING, 'is_private': True},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['note'], 'changed')
        self.public_item.refresh_from_db()
        self.assertEqual(self.public_item.note, 'changed')
        self.assertEqual(self.public_item.status, Shelf.STATUS_READING)
        self.assertTrue(self.public_item.is_private)

    def test_owner_can_patch_with_own_user_param_too(self):
        self.login(self.alice)

        response = self.send('patch', self.public_book, {'note': 'x'}, user=self.alice.id)

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_owner_can_delete_item(self):
        self.login(self.alice)

        response = self.send('delete', self.public_book)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertFalse(Shelf.objects.filter(pk=self.public_item.pk).exists())
        # The book itself is not touched.
        self.assertTrue(Book.objects.filter(pk=self.public_book.pk).exists())

    def test_patch_or_delete_of_book_not_on_shelf_is_404(self):
        stranger_book = make_book('Not On Shelf')
        self.login(self.alice)
        for method in ('patch', 'delete'):
            with self.subTest(method=method):
                response = self.send(method, stranger_book, {'note': 'x'})

                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_ids_that_cannot_exist_in_the_url_are_404(self):
        self.login(self.alice)

        for bad_id in ('abc', '0', str(10 ** 20)):
            for method in ('get', 'patch', 'delete'):
                with self.subTest(book_id=bad_id, method=method):
                    response = getattr(self.client, method)(f'{SHELF_URL}{bad_id}/')

                    self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_making_item_private_hides_it_from_others(self):
        self.login(self.alice)
        self.send('patch', self.public_book, {'is_private': True})
        self.login(self.bob)

        response = self.client.get(SHELF_URL, {'user': self.alice.id})

        self.assertEqual(response.data['results'], [])

    def test_making_item_public_shows_it_to_others(self):
        self.login(self.alice)
        self.send('patch', self.private_book, {'is_private': False})
        self.login(self.bob)

        response = self.client.get(SHELF_URL, {'user': self.alice.id})

        self.assertCountEqual(
            [item['book']['id'] for item in response.data['results']],
            [self.public_book.id, self.private_book.id],
        )


    def test_note_can_be_cleared_with_empty_string(self):
        self.login(self.alice)

        response = self.send('patch', self.public_book, {'note': ''})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.public_item.refresh_from_db()
        self.assertEqual(self.public_item.note, '')

    def test_note_null_is_rejected(self):
        # note is blank=True without null=True, so null is not a valid value.
        self.login(self.alice)

        response = self.send('patch', self.public_book, {'note': None})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('note', response.data)

    def test_overlong_note_is_rejected(self):
        self.login(self.alice)

        response = self.send('patch', self.public_book, {'note': 'x' * 226})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('note', response.data)



    # --- other people's items --------------------------------------------

    def test_other_user_cannot_patch_or_delete(self):
        self.login(self.bob)

        self.assert_write_blocked()

    def test_staff_and_superuser_cannot_patch_or_delete_either(self):
        for label, viewer in (('staff', self.staff), ('superuser', self.superuser)):
            with self.subTest(viewer=label):
                self.login(viewer)

                self.assert_write_blocked()

    def test_anonymous_cannot_patch_or_delete(self):
        self.public_before = self.snapshot(self.public_item)
        self.private_before = self.snapshot(self.private_item)
        for method in ('patch', 'delete'):
            for params in ({}, {'user': self.alice.id}):
                with self.subTest(method=method, params=params):
                    response = self.send(method, self.public_book, {'note': 'x'}, **params)

                    self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
                    self.assert_alices_items_untouched()

    def test_patch_changes_only_own_item_when_book_is_shared(self):
        bobs_item = make_shelf(self.bob, self.public_book, note='bob note')
        self.login(self.alice)

        self.send('patch', self.public_book, {'note': 'alice edit'})

        bobs_item.refresh_from_db()
        self.assertEqual(bobs_item.note, 'bob note')

    def test_delete_removes_only_own_item_when_book_is_shared(self):
        bobs_item = make_shelf(self.bob, self.public_book)
        self.login(self.alice)

        self.send('delete', self.public_book)

        self.assertTrue(Shelf.objects.filter(pk=bobs_item.pk).exists())
        self.assertFalse(Shelf.objects.filter(pk=self.public_item.pk).exists())

    # --- fields that can't be changed ------------------------------------

    def test_changing_book_id_is_rejected(self):
        other_book = make_book('Another Book')
        self.login(self.alice)

        response = self.send('patch', self.public_book, {'book_id': other_book.id})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('book_id', response.data)
        self.public_item.refresh_from_db()
        self.assertEqual(self.public_item.book, self.public_book)

    def test_resending_the_same_book_id_is_allowed(self):
        self.login(self.alice)

        response = self.send(
            'patch', self.public_book,
            {'book_id': self.public_book.id, 'note': 'same book'},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.public_item.refresh_from_db()
        self.assertEqual(self.public_item.book, self.public_book)
        self.assertEqual(self.public_item.note, 'same book')

    def test_user_field_in_patch_is_ignored(self):
        self.login(self.alice)

        response = self.send('patch', self.public_book, {'user': self.bob.id, 'note': 'x'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.public_item.refresh_from_db()
        self.assertEqual(self.public_item.user, self.alice)

    def test_invalid_status_in_patch_is_rejected(self):
        self.login(self.alice)

        response = self.send('patch', self.public_book, {'status': 'bogus'})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('status', response.data)
        self.public_item.refresh_from_db()
        self.assertEqual(self.public_item.status, Shelf.STATUS_TO_READ)

    def test_put_is_not_allowed(self):
        self.login(self.alice)
        before = self.snapshot(self.public_item)

        response = self.send(
            'put', self.public_book,
            {'book_id': self.public_book.id, 'note': 'replaced', 'status': 'reading'},
        )

        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertEqual(self.snapshot(self.public_item), before)

    # --- finished_at ------------------------------------------------------

    def test_setting_status_to_finished_sets_finished_at(self):
        self.login(self.alice)
        before = timezone.now()

        response = self.send('patch', self.public_book, {'status': Shelf.STATUS_FINISHED})

        after = timezone.now()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.public_item.refresh_from_db()
        self.assertTrue(before <= self.public_item.finished_at <= after)
        self.assertIsNotNone(response.data['finished_at'])

    def test_leaving_finished_clears_finished_at(self):
        item = make_shelf(self.alice, make_book('Done'), status=Shelf.STATUS_FINISHED)
        self.assertIsNotNone(item.finished_at)
        self.login(self.alice)

        response = self.send('patch', item.book, {'status': Shelf.STATUS_READING})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        item.refresh_from_db()
        self.assertIsNone(item.finished_at)
        self.assertIsNone(response.data['finished_at'])

    def test_finished_at_kept_when_other_fields_change(self):
        item = make_shelf(self.alice, make_book('Done'), status=Shelf.STATUS_FINISHED)
        original = item.finished_at
        self.login(self.alice)

        self.send('patch', item.book, {'note': 'great ending'})

        item.refresh_from_db()
        self.assertEqual(item.finished_at, original)

    def test_sending_finished_again_keeps_original_finished_at(self):
        item = make_shelf(self.alice, make_book('Done'), status=Shelf.STATUS_FINISHED)
        original = item.finished_at
        self.login(self.alice)

        self.send('patch', item.book, {'status': Shelf.STATUS_FINISHED})

        item.refresh_from_db()
        self.assertEqual(item.finished_at, original)

    def test_finished_at_in_body_is_ignored(self):
        self.login(self.alice)
        before = timezone.now()

        # Not finished: a client-supplied date must not stick.
        self.send('patch', self.public_book, {'finished_at': '2000-01-01T00:00:00Z'})
        self.public_item.refresh_from_db()
        self.assertIsNone(self.public_item.finished_at)

        # Finishing in the same request: the server's time wins.
        self.send(
            'patch', self.public_book,
            {'status': Shelf.STATUS_FINISHED, 'finished_at': '2000-01-01T00:00:00Z'},
        )
        after = timezone.now()
        self.public_item.refresh_from_db()
        self.assertTrue(before <= self.public_item.finished_at <= after)