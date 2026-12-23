from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APITestCase

from apps.catalog.models import Author, Book
from apps.library.models import Shelf

from apps.core.tests.helpers import make_book, make_user

# Assumes backend/urls.py mounts apps.catalog.urls under api/.
AUTHORS_URL = '/api/authors/'
AUTHOR_FIELDS = {'id', 'name', 'bio', 'birth_date', 'books'}


def detail_url(author):
    return f'{AUTHORS_URL}{author.id}/'


def books_url(author):
    return f'{AUTHORS_URL}{author.id}/books/'


class AuthorTestCase(APITestCase):
    """
    Herbert wrote two books, Le Guin one, and "Unpublished Writer" none.
    Alphabetically they come out as Herbert, Unpublished, Le Guin
    (the names sort "Frank", "Unpublished", "Ursula").
    Nobody is logged in until a test calls login().
    """

    def setUp(self):
        self.alice = make_user('alice_01')
        self.staff = make_user('staff_02', is_staff=True)

        self.herbert = Author.objects.create(
            name='Frank Herbert', bio='American sci-fi author.', birth_date='1920-10-08'
        )
        self.le_guin = Author.objects.create(name='Ursula Le Guin')
        self.unpublished = Author.objects.create(name='Unpublished Writer')

        self.dune = make_book('Dune', self.herbert)
        self.messiah = make_book('Dune Messiah', self.herbert)
        self.earthsea = make_book('A Wizard of Earthsea', self.le_guin)

    def login(self, user):
        self.client.force_authenticate(user=user)


class AuthorReadTests(AuthorTestCase):
    def names(self, response):
        return [item['name'] for item in response.data['results']]

    # --- who can read -----------------------------------------------------

    def test_guest_can_list_authors(self):
        response = self.client.get(AUTHORS_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 3)

    def test_guest_can_open_an_author(self):
        response = self.client.get(detail_url(self.herbert))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['id'], self.herbert.id)

    def test_logged_in_users_see_the_same_authors(self):
        for label, viewer in (('regular', self.alice), ('staff', self.staff)):
            with self.subTest(viewer=label):
                self.login(viewer)

                response = self.client.get(AUTHORS_URL)

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data['count'], 3)

    def test_missing_author_is_404(self):
        response = self.client.get(f'{AUTHORS_URL}999999/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_non_numeric_id_is_404(self):
        response = self.client.get(f'{AUTHORS_URL}abc/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- response shape and order ----------------------------------------

    def test_response_shape(self):
        response = self.client.get(detail_url(self.herbert))

        self.assertEqual(set(response.data), AUTHOR_FIELDS)
        self.assertEqual(response.data['name'], 'Frank Herbert')
        self.assertEqual(response.data['bio'], 'American sci-fi author.')
        self.assertEqual(response.data['birth_date'], '1920-10-08')
        self.assertCountEqual(response.data['books'], ['Dune', 'Dune Messiah'])

    def test_author_without_books_or_birth_date(self):
        response = self.client.get(detail_url(self.unpublished))

        self.assertEqual(response.data['books'], [])
        self.assertEqual(response.data['bio'], '')
        self.assertIsNone(response.data['birth_date'])

    def test_authors_are_listed_alphabetically(self):
        response = self.client.get(AUTHORS_URL)

        self.assertEqual(
            self.names(response),
            ['Frank Herbert', 'Unpublished Writer', 'Ursula Le Guin'],
        )

    # --- an author's books ------------------------------------------------

    def test_guest_can_list_an_authors_books(self):
        response = self.client.get(books_url(self.herbert))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertCountEqual(
            [book['title'] for book in response.data], ['Dune', 'Dune Messiah']
        )

    def test_authors_books_are_listed_alphabetically(self):
        response = self.client.get(books_url(self.herbert))

        self.assertEqual(
            [book['title'] for book in response.data],
            ['Dune', 'Dune Messiah'],
        )

    def test_authors_books_do_not_include_other_authors_books(self):
        response = self.client.get(books_url(self.le_guin))

        self.assertEqual(
            [book['title'] for book in response.data], ['A Wizard of Earthsea']
        )

    def test_author_without_books_has_an_empty_list(self):
        response = self.client.get(books_url(self.unpublished))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, [])

    def test_books_of_a_missing_author_is_404(self):
        response = self.client.get(f'{AUTHORS_URL}999999/books/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- number of queries ------------------------------------------------

    def test_list_query_count_does_not_grow_with_author_count(self):
        # Each author shows the titles of their books. Without
        # prefetch_related every extra author would add a query.
        def add_authors(count):
            for i in range(count):
                author = Author.objects.create(name=f'Extra {Author.objects.count()}')
                make_book(f'Extra book {i}', author)

        def count_queries():
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(AUTHORS_URL)
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            return len(queries), len(response.data['results'])

        few_queries, few_items = count_queries()
        add_authors(2)
        many_queries, many_items = count_queries()

        # Guard: the second run really did return more authors.
        self.assertGreater(many_items, few_items)
        self.assertEqual(many_queries, few_queries)


class AuthorWriteTests(AuthorTestCase):
    """Only staff can create, change or delete an author."""  #what about superuser

    PAYLOAD = {'name': 'N. K. Jemisin', 'bio': 'Hugo winner.', 'birth_date': '1972-09-19'}

    def send(self, method, author=None, data=None):
        url = AUTHORS_URL if method == 'post' else detail_url(author)
        if method == 'delete':
            return self.client.delete(url)
        return getattr(self.client, method)(url, data or {}, format='json')

    def snapshot(self, author):
        # Everything a write could change; None once the row is gone.
        return (
            Author.objects.filter(pk=author.pk)
            .values_list('name', 'bio', 'birth_date')
            .first()
        )

    # --- staff ------------------------------------------------------------

    def test_staff_can_create_an_author(self):
        self.login(self.staff)

        response = self.send('post', data=self.PAYLOAD)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        author = Author.objects.get(name='N. K. Jemisin')
        self.assertEqual(author.bio, 'Hugo winner.')
        self.assertEqual(str(author.birth_date), '1972-09-19')
        self.assertEqual(set(response.data), AUTHOR_FIELDS)

    def test_only_the_name_is_required(self):  
        self.login(self.staff)

        response = self.send('post', data={'name': 'Just A Name'})

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        author = Author.objects.get(name='Just A Name')
        self.assertEqual(author.bio, '')
        self.assertIsNone(author.birth_date)

    def test_books_in_the_body_are_ignored(self): #????
        self.login(self.staff)

        response = self.send('post', data={**self.PAYLOAD, 'books': ['Dune']})

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['books'], [])
        self.assertEqual(Book.objects.count(), 3)

    def test_invalid_create_is_rejected(self):
        self.login(self.staff)
        bad_payloads = (
            ('missing name', {'bio': 'x'}, 'name'),
            ('blank name', {'name': ''}, 'name'),
            ('name too long', {'name': 'x' * 101}, 'name'),
            ('bad birth date', {'name': 'X', 'birth_date': 'not-a-date'}, 'birth_date'),
        )
        for label, payload, field in bad_payloads:
            with self.subTest(case=label):
                response = self.send('post', data=payload)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(field, response.data)
        self.assertEqual(Author.objects.count(), 3)

    def test_staff_can_patch_one_field(self):
        self.login(self.staff)

        response = self.send('patch', self.herbert, {'bio': 'Updated bio.'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.herbert.refresh_from_db()
        self.assertEqual(self.herbert.bio, 'Updated bio.')
        self.assertEqual(self.herbert.name, 'Frank Herbert')

    def test_birth_date_can_be_cleared(self):
        self.login(self.staff)

        response = self.send('patch', self.herbert, {'birth_date': None})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.herbert.refresh_from_db()
        self.assertIsNone(self.herbert.birth_date)

    def test_put_replaces_the_author_and_still_needs_a_name(self):  
        self.login(self.staff)

        ok = self.send('put', self.herbert, {'name': 'F. Herbert', 'bio': 'Short.'})
        bad = self.send('put', self.herbert, {'bio': 'No name'})

        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        self.assertEqual(bad.status_code, status.HTTP_400_BAD_REQUEST)
        self.herbert.refresh_from_db()
        self.assertEqual(self.herbert.name, 'F. Herbert')
        self.assertEqual(self.herbert.bio, 'Short.')

    def test_a_write_touches_only_that_author(self):
        before = self.snapshot(self.le_guin)
        self.login(self.staff)

        self.send('patch', self.herbert, {'name': 'Changed'})
        self.send('delete', self.unpublished)

        self.assertEqual(self.snapshot(self.le_guin), before)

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
                    before = self.snapshot(self.unpublished)

                    response = self.send(
                        method, self.unpublished, {**self.PAYLOAD, 'name': 'Hacked'}
                    )

                    self.assertEqual(response.status_code, expected)
                    self.assertEqual(self.snapshot(self.unpublished), before)
                    self.assertEqual(Author.objects.count(), 3)

    def test_missing_author_is_404_for_staff(self):
        self.login(self.staff)
        for method in ('patch', 'put', 'delete'):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    f'{AUTHORS_URL}999999/', {'name': 'x'}, format='json'
                )

                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- deleting ---------------------------------------------------------

    def test_staff_can_delete_an_author_without_books(self):
        self.login(self.staff)

        response = self.send('delete', self.unpublished)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertIsNone(self.snapshot(self.unpublished))

    def test_an_author_with_books_cannot_be_deleted(self):
        self.login(self.staff)

        response = self.send('delete', self.herbert)

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertIn('detail', response.data)
        self.assertIsNotNone(self.snapshot(self.herbert))
        self.assertEqual(Book.objects.filter(authors=self.herbert).count(), 2)

    def test_an_author_whose_book_is_on_a_shelf_cannot_be_deleted_either(self):
        Shelf.objects.create(user=self.alice, book=self.dune)
        self.login(self.staff)

        response = self.send('delete', self.herbert)

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(Shelf.objects.count(), 1)
        self.assertEqual(Book.objects.filter(authors=self.herbert).count(), 2)

    def test_an_author_can_be_deleted_once_their_books_are_gone(self):
        self.login(self.staff)
        Book.objects.filter(authors=self.herbert).delete()

        response = self.send('delete', self.herbert)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)