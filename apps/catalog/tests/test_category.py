from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APITestCase

from apps.catalog.models import Author, Book, Category

from apps.core.tests.helpers import make_book, make_user

# Assumes backend/urls.py mounts apps.catalog.urls under api/.
CATEGORIES_URL = '/api/categories/'
CATEGORY_FIELDS = {'id', 'name', 'books'}


def detail_url(category):
    return f'{CATEGORIES_URL}{category.id}/'


def books_url(category):
    return f'{CATEGORIES_URL}{category.id}/books/'


class CategoryTestCase(APITestCase):
    """
    Sci-Fi has two books, Fantasy has two (one is in both), and "Poetry"
    has none. Alphabetically: Fantasy, Poetry, Sci-Fi.
    Nobody is logged in until a test calls login().
    """

    def setUp(self):
        self.alice = make_user('alice_01')
        self.staff = make_user('staff_02', is_staff=True)

        self.scifi = Category.objects.create(name='Sci-Fi')
        self.fantasy = Category.objects.create(name='Fantasy')
        self.poetry = Category.objects.create(name='Poetry')

        author = Author.objects.create(name='Ursula Le Guin')
        self.dune = make_book('Dune', author, categories=[self.scifi])
        self.left_hand = make_book(
            'The Left Hand of Darkness', author, categories=[self.scifi, self.fantasy]
        )
        self.earthsea = make_book(
            'A Wizard of Earthsea', author, categories=[self.fantasy]
        )

    def login(self, user):
        self.client.force_authenticate(user=user)


class CategoryReadTests(CategoryTestCase):
    def names(self, response):
        return [item['name'] for item in response.data['results']]

    # --- who can read -----------------------------------------------------

    def test_guest_can_list_categories(self):
        response = self.client.get(CATEGORIES_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 3)

    def test_categorys_books_are_listed_alphabetically(self):
        response = self.client.get(books_url(self.scifi))

        self.assertEqual(
            [book['title'] for book in response.data],
            ['Dune', 'The Left Hand of Darkness'],
        )

    def test_guest_can_open_a_category(self):
        response = self.client.get(detail_url(self.scifi))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['id'], self.scifi.id)

    def test_logged_in_users_see_the_same_categories(self):
        for label, viewer in (('regular', self.alice), ('staff', self.staff)):
            with self.subTest(viewer=label):
                self.login(viewer)

                response = self.client.get(CATEGORIES_URL)

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data['count'], 3)

    def test_missing_category_is_404(self):
        response = self.client.get(f'{CATEGORIES_URL}999999/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_non_numeric_id_is_404(self):
        response = self.client.get(f'{CATEGORIES_URL}abc/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- response shape and order ----------------------------------------

    def test_response_shape(self):
        response = self.client.get(detail_url(self.scifi))

        self.assertEqual(set(response.data), CATEGORY_FIELDS)
        self.assertEqual(response.data['name'], 'Sci-Fi')
        self.assertCountEqual(
            response.data['books'], ['Dune', 'The Left Hand of Darkness']
        )

    def test_category_without_books(self):
        response = self.client.get(detail_url(self.poetry))

        self.assertEqual(response.data['books'], [])

    def test_categories_are_listed_alphabetically(self):
        response = self.client.get(CATEGORIES_URL)

        self.assertEqual(self.names(response), ['Fantasy', 'Poetry', 'Sci-Fi'])

    # --- a category's books ----------------------------------------------

    def test_guest_can_list_a_categorys_books(self):
        response = self.client.get(books_url(self.scifi))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertCountEqual(
            [book['title'] for book in response.data],
            ['Dune', 'The Left Hand of Darkness'],
        )

    def test_a_book_in_two_categories_shows_in_both(self):
        for category in (self.scifi, self.fantasy):
            with self.subTest(category=category.name):
                response = self.client.get(books_url(category))

                titles = [book['title'] for book in response.data]
                self.assertIn('The Left Hand of Darkness', titles)

    def test_categorys_books_do_not_include_other_categories(self):
        response = self.client.get(books_url(self.fantasy))

        self.assertNotIn('Dune', [book['title'] for book in response.data])

    def test_category_without_books_has_an_empty_list(self):
        response = self.client.get(books_url(self.poetry))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, [])

    def test_books_of_a_missing_category_is_404(self):
        response = self.client.get(f'{CATEGORIES_URL}999999/books/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- number of queries ------------------------------------------------

    def test_list_query_count_does_not_grow_with_category_count(self):
        # Each category shows the titles of its books. Without
        # prefetch_related every extra category would add a query.
        author = Author.objects.get(name='Ursula Le Guin')

        def add_categories(count):
            for i in range(count):
                category = Category.objects.create(
                    name=f'Extra {Category.objects.count()}'
                )
                make_book(f'Extra book {i}', author, categories=[category])

        def count_queries():
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(CATEGORIES_URL)
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            return len(queries), len(response.data['results'])

        few_queries, few_items = count_queries()
        add_categories(2)
        many_queries, many_items = count_queries()

        # Guard: the second run really did return more categories.
        self.assertGreater(many_items, few_items)
        self.assertEqual(many_queries, few_queries)


class CategoryWriteTests(CategoryTestCase):
    """Only staff can create, change or delete a category."""

    def send(self, method, category=None, data=None):
        url = CATEGORIES_URL if method == 'post' else detail_url(category)
        if method == 'delete':
            return self.client.delete(url)
        return getattr(self.client, method)(url, data or {}, format='json')

    def snapshot(self, category):
        # Everything a write could change; None once the row is gone.
        return Category.objects.filter(pk=category.pk).values_list('name').first()

    # --- staff ------------------------------------------------------------

    def test_staff_can_create_a_category(self):
        self.login(self.staff)

        response = self.send('post', data={'name': 'Horror'})

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(Category.objects.filter(name='Horror').exists())
        self.assertEqual(set(response.data), CATEGORY_FIELDS)

    def test_books_in_the_body_are_ignored(self):
        self.login(self.staff)

        response = self.send('post', data={'name': 'Horror', 'books': ['Dune']})

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['books'], [])

    def test_invalid_create_is_rejected(self):
        self.login(self.staff)
        bad_payloads = (
            ('missing name', {}),
            ('blank name', {'name': ''}),
            ('name too long', {'name': 'x' * 101}),
        )
        for label, payload in bad_payloads:
            with self.subTest(case=label):
                response = self.send('post', data=payload)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn('name', response.data)
        self.assertEqual(Category.objects.count(), 3)

    def test_duplicate_name_is_rejected(self):
        self.login(self.staff)

        response = self.send('post', data={'name': 'Sci-Fi'})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('name', response.data)
        self.assertEqual(Category.objects.count(), 3)

    def test_renaming_to_an_existing_name_is_rejected(self):
        self.login(self.staff)
        before = self.snapshot(self.poetry)

        response = self.send('patch', self.poetry, {'name': 'Fantasy'})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.snapshot(self.poetry), before)

    def test_keeping_the_same_name_is_not_a_duplicate(self):
        self.login(self.staff)

        response = self.send('patch', self.poetry, {'name': 'Poetry'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_staff_can_rename_a_category(self):
        self.login(self.staff)

        response = self.send('patch', self.scifi, {'name': 'Science Fiction'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.scifi.refresh_from_db()
        self.assertEqual(self.scifi.name, 'Science Fiction')
        self.assertEqual(self.scifi.books.count(), 2)

    def test_put_replaces_the_category_and_still_needs_a_name(self):
        self.login(self.staff)

        ok = self.send('put', self.poetry, {'name': 'Verse'})
        bad = self.send('put', self.poetry, {})

        self.assertEqual(ok.status_code, status.HTTP_200_OK)
        self.assertEqual(bad.status_code, status.HTTP_400_BAD_REQUEST)
        self.poetry.refresh_from_db()
        self.assertEqual(self.poetry.name, 'Verse')

    def test_a_write_touches_only_that_category(self):
        before = self.snapshot(self.fantasy)
        self.login(self.staff)

        self.send('patch', self.scifi, {'name': 'Changed'})
        self.send('delete', self.poetry)

        self.assertEqual(self.snapshot(self.fantasy), before)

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
                    before = self.snapshot(self.poetry)

                    response = self.send(method, self.poetry, {'name': 'Hacked'})

                    self.assertEqual(response.status_code, expected)
                    self.assertEqual(self.snapshot(self.poetry), before)
                    self.assertEqual(Category.objects.count(), 3)

    def test_missing_category_is_404_for_staff(self):
        self.login(self.staff)
        for method in ('patch', 'put', 'delete'):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    f'{CATEGORIES_URL}999999/', {'name': 'x'}, format='json'
                )

                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- deleting ---------------------------------------------------------

    def test_staff_can_delete_a_category_without_books(self):
        self.login(self.staff)

        response = self.send('delete', self.poetry)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertIsNone(self.snapshot(self.poetry))

    def test_deleting_a_category_keeps_its_books_but_unlinks_them(self):
        self.login(self.staff)

        response = self.send('delete', self.scifi)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertIsNone(self.snapshot(self.scifi))
        self.assertEqual(Book.objects.count(), 3)
        self.assertEqual(self.dune.categories.count(), 0)
        # A book that was also in another category keeps that one.
        self.assertEqual(
            list(self.left_hand.categories.values_list('name', flat=True)),
            ['Fantasy'],
        )