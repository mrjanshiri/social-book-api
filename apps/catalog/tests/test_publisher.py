from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APITestCase

from apps.catalog.models import Author, Book, Publisher

from apps.core.tests.helpers import make_book, make_user

# Assumes backend/urls.py mounts apps.catalog.urls under api/.
PUBLISHERS_URL = '/api/publishers/'
PUBLISHER_FIELDS = {'id', 'name', 'address', 'books'}


def detail_url(publisher):
    return f'{PUBLISHERS_URL}{publisher.id}/'


def books_url(publisher):
    return f'{PUBLISHERS_URL}{publisher.id}/books/'


class PublisherTestCase(APITestCase):
    """
    Ace published two books, Penguin one, and "Indie Press" none.
    Alphabetically: Ace, Indie Press, Penguin.
    Nobody is logged in until a test calls login().
    """

    def setUp(self):
        self.alice = make_user('alice_01')
        self.staff = make_user('staff_02', is_staff=True)

        self.ace = Publisher.objects.create(name='Ace', address='New York')
        self.penguin = Publisher.objects.create(name='Penguin')
        self.indie = Publisher.objects.create(name='Indie Press')

        author = Author.objects.create(name='Frank Herbert')
        self.dune = make_book('Dune', author, self.ace)
        self.messiah = make_book('Dune Messiah', author, self.ace)
        self.earthsea = make_book('A Wizard of Earthsea', author, self.penguin)

    def login(self, user):
        self.client.force_authenticate(user=user)


class PublisherReadTests(PublisherTestCase):
    def names(self, response):
        return [item['name'] for item in response.data['results']]

    # --- who can read -----------------------------------------------------

    def test_guest_can_list_publishers(self):
        response = self.client.get(PUBLISHERS_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 3)

    def test_guest_can_open_a_publisher(self):
        response = self.client.get(detail_url(self.ace))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['id'], self.ace.id)

    def test_logged_in_users_see_the_same_publishers(self):
        for label, viewer in (('regular', self.alice), ('staff', self.staff)):
            with self.subTest(viewer=label):
                self.login(viewer)

                response = self.client.get(PUBLISHERS_URL)

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data['count'], 3)

    def test_missing_publisher_is_404(self):
        response = self.client.get(f'{PUBLISHERS_URL}999999/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_non_numeric_id_is_404(self):
        response = self.client.get(f'{PUBLISHERS_URL}abc/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- response shape and order ----------------------------------------

    def test_response_shape(self):
        response = self.client.get(detail_url(self.ace))

        self.assertEqual(set(response.data), PUBLISHER_FIELDS)
        self.assertEqual(response.data['name'], 'Ace')
        self.assertEqual(response.data['address'], 'New York')
        self.assertCountEqual(response.data['books'], ['Dune', 'Dune Messiah'])

    def test_publisher_without_books_or_address(self):
        response = self.client.get(detail_url(self.indie))

        self.assertEqual(response.data['books'], [])
        self.assertEqual(response.data['address'], '')

    def test_publishers_are_listed_alphabetically(self):
        response = self.client.get(PUBLISHERS_URL)

        self.assertEqual(self.names(response), ['Ace', 'Indie Press', 'Penguin'])

    # --- a publisher's books ---------------------------------------------

    def test_guest_can_list_a_publishers_books(self):
        response = self.client.get(books_url(self.ace))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertCountEqual(
            [book['title'] for book in response.data], ['Dune', 'Dune Messiah']
        )

    def test_publishers_books_are_listed_alphabetically(self):
        response = self.client.get(books_url(self.ace))

        self.assertEqual(
            [book['title'] for book in response.data],
            ['Dune', 'Dune Messiah'],
        )

    def test_publishers_books_do_not_include_other_publishers_books(self):
        response = self.client.get(books_url(self.penguin))

        self.assertEqual(
            [book['title'] for book in response.data], ['A Wizard of Earthsea']
        )

    def test_publisher_without_books_has_an_empty_list(self):
        response = self.client.get(books_url(self.indie))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, [])

    def test_books_of_a_missing_publisher_is_404(self):
        response = self.client.get(f'{PUBLISHERS_URL}999999/books/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- number of queries ------------------------------------------------

    def test_list_query_count_does_not_grow_with_publisher_count(self):
        # Each publisher shows the titles of its books. Without
        # prefetch_related every extra publisher would add a query.
        author = Author.objects.get(name='Frank Herbert')

        def add_publishers(count):
            for i in range(count):
                publisher = Publisher.objects.create(
                    name=f'Extra {Publisher.objects.count()}'
                )
                make_book(f'Extra book {i}', author, publisher)

        def count_queries():
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(PUBLISHERS_URL)
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            return len(queries), len(response.data['results'])

        few_queries, few_items = count_queries()
        add_publishers(2)
        many_queries, many_items = count_queries()

        # Guard: the second run really did return more publishers.
        self.assertGreater(many_items, few_items)
        self.assertEqual(many_queries, few_queries)


class PublisherWriteTests(PublisherTestCase):
    """Only staff can create, change or delete a publisher."""

    PAYLOAD = {'name': 'Tor Books', 'address': 'New York'}

    def send(self, method, publisher=None, data=None):
        url = PUBLISHERS_URL if method == 'post' else detail_url(publisher)
        if method == 'delete':
            return self.client.delete(url)
        return getattr(self.client, method)(url, data or {}, format='json')

    def snapshot(self, publisher):
        # Everything a write could change; None once the row is gone.
        return (
            Publisher.objects.filter(pk=publisher.pk)
            .values_list('name', 'address')
            .first()
        )

    # --- staff ------------------------------------------------------------

    def test_staff_can_create_a_publisher(self):
        self.login(self.staff)

        response = self.send('post', data=self.PAYLOAD)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        publisher = Publisher.objects.get(name='Tor Books')
        self.assertEqual(publisher.address, 'New York')
        self.assertEqual(set(response.data), PUBLISHER_FIELDS)

    def test_only_the_name_is_required(self):
        self.login(self.staff)

        response = self.send('post', data={'name': 'Just A Name'})

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Publisher.objects.get(name='Just A Name').address, '')

    def test_books_in_the_body_are_ignored(self):
        self.login(self.staff)

        response = self.send('post', data={**self.PAYLOAD, 'books': ['Dune']})

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['books'], [])

    def test_invalid_create_is_rejected(self):
        self.login(self.staff)
        bad_payloads = (
            ('missing name', {'address': 'x'}, 'name'),
            ('blank name', {'name': ''}, 'name'),
            ('name too long', {'name': 'x' * 101}, 'name'),
            ('address too long', {'name': 'X', 'address': 'x' * 256}, 'address'),
        )
        for label, payload, field in bad_payloads:
            with self.subTest(case=label):
                response = self.send('post', data=payload)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(field, response.data)
        self.assertEqual(Publisher.objects.count(), 3)

    def test_staff_can_patch_one_field(self): 
        self.login(self.staff)

        response = self.send('patch', self.ace, {'address': 'London'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.ace.refresh_from_db()
        self.assertEqual(self.ace.address, 'London')
        self.assertEqual(self.ace.name, 'Ace')

    def test_put_replaces_the_publisher_and_still_needs_a_name(self):
        self.login(self.staff)

        ok = self.send('put', self.ace, {'name': 'Ace Books'})
        bad = self.send('put', self.ace, {'address': 'No name'})

        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        self.assertEqual(bad.status_code, status.HTTP_400_BAD_REQUEST)
        self.ace.refresh_from_db()
        self.assertEqual(self.ace.name, 'Ace Books')

    def test_a_write_touches_only_that_publisher(self):
        before = self.snapshot(self.penguin)
        self.login(self.staff)

        self.send('patch', self.ace, {'name': 'Changed'})
        self.send('delete', self.indie)

        self.assertEqual(self.snapshot(self.penguin), before)

    # --- everyone else ----------------------------------------------------

    def test_guest_and_regular_user_cannot_write(self):
        viewers = (
            ('guest', None, status.HTTP_401_UNAUTHORIZED),
            ('regular', self.alice, status.HTTP_403_FORBIDDEN),
        )
        for label, viewer, expected in viewers:
            for method in ('post', 'patch', 'put', 'delete'):
                with self.subTest(viewer=label, method=method):
                    self.client.force_authenticate(user=viewer)
                    before = self.snapshot(self.indie)

                    response = self.send(
                        method, self.indie, {**self.PAYLOAD, 'name': 'Hacked'}
                    )

                    self.assertEqual(response.status_code, expected)
                    self.assertEqual(self.snapshot(self.indie), before)
                    self.assertEqual(Publisher.objects.count(), 3)

    def test_missing_publisher_is_404_for_staff(self):
        self.login(self.staff)
        for method in ('patch', 'put', 'delete'):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    f'{PUBLISHERS_URL}999999/', {'name': 'x'}, format='json'
                )

                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- deleting ---------------------------------------------------------

    def test_staff_can_delete_a_publisher_without_books(self):
        self.login(self.staff)

        response = self.send('delete', self.indie)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertIsNone(self.snapshot(self.indie))

    def test_deleting_a_publisher_keeps_its_books_without_a_publisher(self):
        self.login(self.staff)

        response = self.send('delete', self.ace)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertIsNone(self.snapshot(self.ace))
        self.assertEqual(Book.objects.count(), 3)
        for book in (self.dune, self.messiah):
            book.refresh_from_db()
            self.assertIsNone(book.publisher)
        self.earthsea.refresh_from_db()
        self.assertEqual(self.earthsea.publisher, self.penguin)