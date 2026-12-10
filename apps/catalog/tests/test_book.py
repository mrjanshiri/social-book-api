import itertools

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APITestCase

from apps.catalog.models import Author, Book, Category, Publisher
from apps.reviews.models import Review

User = get_user_model()

# Assumes backend/urls.py mounts apps.catalog.urls under api/.
BOOKS_URL = '/api/books/'
PASSWORD = 'S3cure-pass!'
BOOK_FIELDS = {
    'id', 'title', 'author', 'publisher', 'categories', 'publication_date',
    'isbn', 'pages', 'description', 'average_rating', 'reviews', 'added_by',
}

_isbn_counter = itertools.count(1)


def make_user(username='alice_01', **extra):
    return User.objects.create_user(
        username=username, email=f'{username}@example.com', password=PASSWORD, **extra
    )


def make_book(title, author, publisher=None, categories=(), date='2000-01-01',
              rating=0.0, **extra):
    # The ORM doesn't run the serializer's ISBN check, so any unique
    # 13-character string is enough here.
    book = Book.objects.create(
        title=title,
        author=author,
        publisher=publisher,
        publication_date=date,
        isbn=f'97800000{next(_isbn_counter):05d}',
        pages=300,
        average_rating=rating,
        **extra,
    )
    book.categories.set(categories)
    return book


def detail_url(book):
    return f'{BOOKS_URL}{book.id}/'


class BookTestCase(APITestCase):
    """
    Four books, so everything fits on one page (PAGE_SIZE is 5):

        Dune             Herbert  Ace      sci-fi            1965-08-01  4.5
        Dune Messiah     Herbert  Ace      sci-fi            1969-10-15  3.0
        Left Hand        Le Guin  Penguin  sci-fi + fantasy  1969-03-01  5.0
        Earthsea         Le Guin  (none)   fantasy           1968-11-01  0.0

    Nobody is logged in until a test calls login().
    """

    def setUp(self):
        self.alice = make_user('alice_01')
        self.staff = make_user('staff_02', is_staff=True)

        self.herbert = Author.objects.create(name='Frank Herbert')
        self.le_guin = Author.objects.create(name='Ursula Le Guin')
        self.ace = Publisher.objects.create(name='Ace')
        self.penguin = Publisher.objects.create(name='Penguin')
        self.scifi = Category.objects.create(name='Sci-Fi')
        self.fantasy = Category.objects.create(name='Fantasy')

        self.dune = make_book(
            'Dune', self.herbert, self.ace, [self.scifi], '1965-08-01', 4.5
        )
        self.messiah = make_book(
            'Dune Messiah', self.herbert, self.ace, [self.scifi], '1969-10-15', 3.0
        )
        self.left_hand = make_book(
            'The Left Hand of Darkness', self.le_guin, self.penguin,
            [self.scifi, self.fantasy], '1969-03-01', 5.0,
        )
        self.earthsea = make_book(
            'A Wizard of Earthsea', self.le_guin, None,
            [self.fantasy], '1968-11-01', 0.0,
        )

    def login(self, user):
        self.client.force_authenticate(user=user)


class BookReadTests(BookTestCase):
    def ids(self, response):
        return [item['id'] for item in response.data['results']]

    # --- who can read -----------------------------------------------------

    def test_guest_can_list_books(self):
        response = self.client.get(BOOKS_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 4)

    def test_guest_can_open_a_book(self):
        response = self.client.get(detail_url(self.dune))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['id'], self.dune.id)

    def test_logged_in_users_see_the_same_books(self):
        for label, viewer in (('regular', self.alice), ('staff', self.staff)):
            with self.subTest(viewer=label):
                self.login(viewer)

                response = self.client.get(BOOKS_URL)

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data['count'], 4)

    def test_missing_book_is_404(self):
        response = self.client.get(f'{BOOKS_URL}999999/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_non_numeric_id_is_404(self):
        response = self.client.get(f'{BOOKS_URL}abc/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- response shape ---------------------------------------------------

    def test_response_shape(self):
        response = self.client.get(detail_url(self.left_hand))

        self.assertEqual(set(response.data), BOOK_FIELDS)
        self.assertEqual(response.data['title'], 'The Left Hand of Darkness')
        self.assertEqual(response.data['author'], 'Ursula Le Guin')
        self.assertEqual(response.data['publisher'], 'Penguin')
        self.assertCountEqual(response.data['categories'], ['Sci-Fi', 'Fantasy'])
        self.assertEqual(response.data['publication_date'], '1969-03-01')
        self.assertEqual(response.data['pages'], 300)
        self.assertEqual(response.data['average_rating'], 5.0)

    def test_write_only_fields_are_not_returned(self):
        response = self.client.get(detail_url(self.dune))

        for field in ('author_id', 'publisher_id', 'category_ids'):
            with self.subTest(field=field):
                self.assertNotIn(field, response.data)

    def test_book_without_a_publisher_shows_none(self):
        response = self.client.get(detail_url(self.earthsea))

        self.assertIsNone(response.data['publisher'])

    def test_added_by_shows_the_username(self):
        book = make_book('Added By Alice', self.herbert, added_by=self.alice)

        response = self.client.get(detail_url(book))

        self.assertEqual(response.data['added_by'], 'alice_01')
        self.assertIsNone(self.client.get(detail_url(self.dune)).data['added_by'])

    def test_reviews_are_embedded_in_the_book(self):
        Review.objects.create(book=self.dune, user=self.alice, rating=4, comment='Great')

        response = self.client.get(detail_url(self.dune))

        self.assertEqual(len(response.data['reviews']), 1)
        review = response.data['reviews'][0]
        self.assertEqual(review['user'], 'alice_01')
        self.assertEqual(review['rating'], 4)
        self.assertEqual(review['comment'], 'Great')
        self.assertEqual(self.client.get(detail_url(self.messiah)).data['reviews'], [])

    # --- filters ----------------------------------------------------------

    def test_filter_by_title_ignores_case_and_matches_part_of_it(self):
        for term in ('dune', 'DUNE', 'messiah'):
            with self.subTest(term=term):
                response = self.client.get(BOOKS_URL, {'title': term})

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertTrue(
                    all(term.lower() in item['title'].lower()
                        for item in response.data['results'])
                )
                self.assertGreaterEqual(response.data['count'], 1)

        both = self.client.get(BOOKS_URL, {'title': 'dune'})
        self.assertCountEqual(self.ids(both), [self.dune.id, self.messiah.id])

    def test_filter_by_one_category(self):
        response = self.client.get(BOOKS_URL, {'categories': self.fantasy.id})

        self.assertCountEqual(
            self.ids(response), [self.left_hand.id, self.earthsea.id]
        )

    def test_filter_by_several_categories_matches_any_without_duplicates(self):
        # Left Hand has both categories but must appear once.
        response = self.client.get(
            BOOKS_URL, {'categories': [self.scifi.id, self.fantasy.id]}
        )

        self.assertEqual(response.data['count'], 4)
        self.assertEqual(len(set(self.ids(response))), 4)

    def test_filter_by_publisher_name(self):
        response = self.client.get(BOOKS_URL, {'publisher': 'ace'})

        # A book without a publisher never matches.
        self.assertCountEqual(self.ids(response), [self.dune.id, self.messiah.id])

    def test_filter_by_publication_date_includes_the_boundary(self):
        after = self.client.get(BOOKS_URL, {'published_after': '1969-03-01'})
        before = self.client.get(BOOKS_URL, {'published_before': '1965-08-01'})

        self.assertCountEqual(self.ids(after), [self.messiah.id, self.left_hand.id])
        self.assertEqual(self.ids(before), [self.dune.id])

    def test_filter_by_average_rating_includes_the_boundary(self):
        high = self.client.get(BOOKS_URL, {'min_average_rating': 4.5})
        low = self.client.get(BOOKS_URL, {'max_average_rating': 3})

        self.assertCountEqual(self.ids(high), [self.dune.id, self.left_hand.id])
        self.assertCountEqual(self.ids(low), [self.messiah.id, self.earthsea.id])

    def test_filters_combine(self):
        response = self.client.get(
            BOOKS_URL,
            {'categories': self.fantasy.id, 'published_after': '1969-01-01'},
        )

        self.assertEqual(self.ids(response), [self.left_hand.id])

    def test_filter_with_no_match_returns_an_empty_list(self):
        response = self.client.get(BOOKS_URL, {'title': 'no such book'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 0)
        self.assertEqual(response.data['results'], [])

    def test_invalid_filter_values_return_400(self):
        bad_queries = (
            {'categories': 'abc'},
            {'categories': 999999},
            {'published_after': 'not-a-date'},
            {'published_before': '2000-13-45'},
            {'min_average_rating': 'x'},
            {'max_average_rating': 'x'},
        )
        for query in bad_queries:
            with self.subTest(query=query):
                response = self.client.get(BOOKS_URL, query)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    # --- number of queries ------------------------------------------------

    def test_list_query_count_does_not_grow_with_book_count(self):
        # Each book shows its author, publisher, categories and reviews.
        # Without select_related / prefetch_related every extra book would
        # add queries. Only the "Extra" books are listed, so the page never
        # fills up (PAGE_SIZE is 5), and the first one already has reviews
        # (the reviewers' query only runs when some review exists).
        def add_books(count):
            for _ in range(count):
                number = Book.objects.count()
                book = make_book(
                    f'Extra {number}', self.herbert, self.ace,
                    [self.scifi, self.fantasy],
                )
                for j in range(2):
                    reviewer = make_user(f'reviewer_{number}_{j}')
                    Review.objects.create(book=book, user=reviewer, rating=3)

        def count_queries():
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(BOOKS_URL, {'title': 'Extra'})
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            return len(queries), len(response.data['results'])

        add_books(1)
        few_queries, few_items = count_queries()
        add_books(3)
        many_queries, many_items = count_queries()

        # Guard: the second run really did return more books.
        self.assertGreater(many_items, few_items)
        self.assertEqual(many_queries, few_queries)

    def test_books_are_listed_alphabetically(self):
        response = self.client.get(BOOKS_URL)

        titles = [item['title'] for item in response.data['results']]
        self.assertEqual(
            titles,
            ['A Wizard of Earthsea', 'Dune', 'Dune Messiah',
             'The Left Hand of Darkness'],
        )