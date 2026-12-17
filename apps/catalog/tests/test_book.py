import itertools

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APITestCase

from apps.catalog.models import Author, Book, Category, Publisher
from apps.reviews.models import Review
from apps.library.models import Shelf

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


    def test_filter_by_author_name(self):
        response = self.client.get(BOOKS_URL, {'author': 'herbert'})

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


class BookCreateTests(BookTestCase):
    """
    Only staff can add a book for now; regular users will get an ISBN
    lookup endpoint later (until then they are told so).
    """

    ISBN = '9780306406157'  # a valid ISBN-13; its ISBN-10 is 0306406152

    def setUp(self):
        super().setUp()
        self.login(self.staff)

    def payload(self, **overrides):
        data = {
            'title': 'Children of Dune',
            'author_id': self.herbert.id,
            'category_ids': [self.scifi.id],
            'publication_date': '1976-04-21',
            'isbn': self.ISBN,
            'pages': 444,
        }
        data.update(overrides)
        return data

    def add(self, **overrides):
        return self.client.post(BOOKS_URL, self.payload(**overrides), format='json')

    def add_without(self, field):
        data = self.payload()
        del data[field]
        return self.client.post(BOOKS_URL, data, format='json')

    # --- creating ---------------------------------------------------------

    def test_staff_can_create_a_book(self):
        response = self.add(description='Third Dune book.')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        book = Book.objects.get(title='Children of Dune')
        self.assertEqual(book.author, self.herbert)
        self.assertEqual(str(book.publication_date), '1976-04-21')
        self.assertEqual(book.isbn, self.ISBN)
        self.assertEqual(book.pages, 444)
        self.assertEqual(book.description, 'Third Dune book.')
        self.assertEqual(set(response.data), BOOK_FIELDS)
        self.assertEqual(response.data['author'], 'Frank Herbert')
        self.assertEqual(Book.objects.count(), 5)

    def test_superuser_can_create_a_book(self):
        self.login(make_user('root_03', is_staff=True, is_superuser=True))

        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_added_by_is_the_creator(self):
        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Book.objects.get(title='Children of Dune').added_by, self.staff)
        self.assertEqual(response.data['added_by'], 'staff_02')

    def test_read_only_fields_in_the_body_are_ignored(self):
        response = self.add(
            id=9999,
            average_rating=5.0,
            added_by=self.alice.id,
            reviews=[{'rating': 5}],
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        book = Book.objects.get(title='Children of Dune')
        self.assertNotEqual(book.pk, 9999)
        self.assertEqual(book.average_rating, 0.0)
        self.assertEqual(book.added_by, self.staff)
        self.assertEqual(book.reviews.count(), 0)

    def test_description_is_optional(self):
        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Book.objects.get(title='Children of Dune').description, '')

    # --- publisher and categories ----------------------------------------

    def test_publisher_is_optional(self):
        omitted = self.add()
        explicit_null = self.add(
            title='Another', isbn='9781402894626', publisher_id=None
        )

        self.assertEqual(omitted.status_code, status.HTTP_201_CREATED)
        self.assertEqual(explicit_null.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(omitted.data['publisher'])
        self.assertIsNone(explicit_null.data['publisher'])

    def test_publisher_can_be_set(self):
        response = self.add(publisher_id=self.penguin.id)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['publisher'], 'Penguin')

    def test_a_book_can_have_several_categories(self):
        response = self.add(category_ids=[self.scifi.id, self.fantasy.id])

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertCountEqual(response.data['categories'], ['Sci-Fi', 'Fantasy'])

    def test_a_book_can_be_created_with_no_categories(self):
        response = self.add(category_ids=[])

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data['categories'], [])
        book = Book.objects.get(title='Children of Dune')
        self.assertEqual(book.categories.count(), 0)

    # --- ISBN -------------------------------------------------------------

    def test_every_isbn_form_is_stored_as_a_plain_isbn13(self):
        forms = (
            ('13 plain', '9781402894626', '9781402894626'),
            ('13 with hyphens', '978-0-596-52068-7', '9780596520687'),
            ('13 with spaces', '978 0 306 40615 7', '9780306406157'),
            ('10 plain', '0596007124', '9780596007126'),
            ('10 with hyphens', '0-201-53082-1', '9780201530827'),
            ('10 ending in lowercase x', '080442957x', '9780804429573'),
        )
        for label, sent, stored in forms:
            with self.subTest(form=label):
                response = self.add(title=f'Book {label}', isbn=sent)

                self.assertEqual(response.status_code, status.HTTP_201_CREATED)
                self.assertEqual(response.data['isbn'], stored)
                self.assertEqual(Book.objects.get(title=f'Book {label}').isbn, stored)

    def test_invalid_isbn_is_rejected(self):
        bad_values = (
            ('wrong ISBN-13 checksum', '9780306406158'),
            ('wrong ISBN-10 checksum', '0306406153'),
            ('too short', '123'),
            ('too long', '97803064061571'),
            ('not digits', 'abcdefghij'),
            ('blank', ''),
            ('null', None),
        )
        for label, value in bad_values:
            with self.subTest(isbn=label):
                response = self.add(isbn=value)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn('isbn', response.data)
        self.assertEqual(Book.objects.count(), 4)

    def test_duplicate_isbn_is_rejected_in_every_form(self):
        Book.objects.filter(pk=self.dune.pk).update(isbn=self.ISBN)
        same_book = (
            ('same', '9780306406157'),
            ('with hyphens', '978-0-306-40615-7'),
            ('as ISBN-10', '0306406152'),
            ('as ISBN-10 with hyphens', '0-306-40615-2'),
        )
        for label, value in same_book:
            with self.subTest(form=label):
                response = self.add(isbn=value)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn('isbn', response.data)
        self.assertEqual(Book.objects.count(), 4)

    # --- validation -------------------------------------------------------

    def test_required_fields_are_enforced(self):
        for field in ('title', 'author_id', 'category_ids', 'publication_date',
                      'pages', 'isbn'):
            with self.subTest(missing=field):
                response = self.add_without(field)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(field, response.data)
        self.assertEqual(Book.objects.count(), 4)

    def test_invalid_values_are_rejected(self):
        bad_values = (
            ('blank title', {'title': ''}, 'title'),
            ('title too long', {'title': 'x' * 201}, 'title'),
            ('unknown author', {'author_id': 999999}, 'author_id'),
            ('unknown publisher', {'publisher_id': 999999}, 'publisher_id'),
            ('unknown category', {'category_ids': [999999]}, 'category_ids'),
            ('categories not a list', {'category_ids': 'abc'}, 'category_ids'),
            ('bad date', {'publication_date': 'not-a-date'}, 'publication_date'),
            ('negative pages', {'pages': -1}, 'pages'),
            ('pages not a number', {'pages': 'many'}, 'pages'),
        )
        for label, override, field in bad_values:
            with self.subTest(case=label):
                response = self.add(**override)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(field, response.data)
        self.assertEqual(Book.objects.count(), 4)

    # --- everyone else ----------------------------------------------------

    def test_regular_user_is_told_book_adding_is_coming_soon(self):
        self.login(self.alice)

        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn('ISBN lookup', str(response.data['detail']))
        self.assertEqual(Book.objects.count(), 4)

    def test_guest_cannot_create(self):
        self.client.force_authenticate(user=None)

        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(Book.objects.count(), 4)


class BookWriteTests(BookTestCase):
    """
    Changing and deleting books. Staff can do everything. A regular user
    can only PATCH a book they added (such a book can only be made through
    the ORM today, and which fields they may send is not decided yet, so
    that is not tested beyond "it works").
    """

    def send(self, method, book, data=None):
        url = detail_url(book)
        if method == 'delete':
            return self.client.delete(url)
        return getattr(self.client, method)(url, data or {}, format='json')

    def snapshot(self, book):
        # Everything a write could change; None once the row is gone.
        row = (
            Book.objects.filter(pk=book.pk)
            .values_list(
                'title', 'author_id', 'publisher_id', 'publication_date',
                'isbn', 'pages', 'description', 'average_rating', 'added_by_id',
            )
            .first()
        )
        if row is None:
            return None
        categories = tuple(
            sorted(book.categories.values_list('id', flat=True))
        )
        return row + (categories,)

    # --- staff: PATCH -----------------------------------------------------

    def test_staff_can_patch_one_field(self):
        self.login(self.staff)
        before = self.snapshot(self.dune)

        response = self.send('patch', self.dune, {'title': 'Dune (Revised)'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['title'], 'Dune (Revised)')
        after = self.snapshot(self.dune)
        self.assertEqual(after[0], 'Dune (Revised)')
        self.assertEqual(after[1:], before[1:])

    def test_staff_can_change_author_publisher_and_categories(self):
        self.login(self.staff)

        response = self.send(
            'patch', self.dune,
            {
                'author_id': self.le_guin.id,
                'publisher_id': self.penguin.id,
                'category_ids': [self.fantasy.id],
            },
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.dune.refresh_from_db()
        self.assertEqual(self.dune.author, self.le_guin)
        self.assertEqual(self.dune.publisher, self.penguin)
        self.assertEqual(list(self.dune.categories.all()), [self.fantasy])

    def test_categories_can_be_cleared_with_an_empty_list(self):
        self.login(self.staff)

        response = self.send('patch', self.left_hand, {'category_ids': []})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.left_hand.categories.count(), 0)

    def test_publisher_can_be_cleared_with_null(self):
        self.login(self.staff)

        response = self.send('patch', self.dune, {'publisher_id': None})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.dune.refresh_from_db()
        self.assertIsNone(self.dune.publisher)

    def test_patching_another_field_keeps_categories_and_publisher(self):
        self.login(self.staff)

        self.send('patch', self.left_hand, {'title': 'Changed'})

        self.left_hand.refresh_from_db()
        self.assertEqual(self.left_hand.publisher, self.penguin)
        self.assertCountEqual(
            self.left_hand.categories.all(), [self.scifi, self.fantasy]
        )

    def test_isbn_is_normalized_on_patch_too(self):
        self.login(self.staff)

        response = self.send('patch', self.dune, {'isbn': '0-306-40615-2'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.dune.refresh_from_db()
        self.assertEqual(self.dune.isbn, '9780306406157')

    def test_sending_a_books_own_isbn_is_not_a_duplicate(self):
        Book.objects.filter(pk=self.dune.pk).update(isbn='9780306406157')
        self.login(self.staff)

        for value in ('9780306406157', '0306406152'):
            with self.subTest(isbn=value):
                response = self.send('patch', self.dune, {'isbn': value})

                self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_isbn_of_another_book_is_rejected(self):
        Book.objects.filter(pk=self.messiah.pk).update(isbn='9780306406157')
        self.login(self.staff)
        before = self.snapshot(self.dune)

        for value in ('9780306406157', '978-0-306-40615-7', '0306406152'):
            with self.subTest(isbn=value):
                response = self.send('patch', self.dune, {'isbn': value})

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn('isbn', response.data)
                self.assertEqual(self.snapshot(self.dune), before)

    def test_invalid_patch_is_rejected_and_changes_nothing(self):
        self.login(self.staff)
        bad_values = (
            ('unknown author', {'author_id': 999999}),
            ('unknown category', {'category_ids': [999999]}),
            ('negative pages', {'pages': -1}),
            ('blank title', {'title': ''}),
            ('wrong ISBN checksum', {'isbn': '9780306406158'}),
        )
        for label, data in bad_values:
            with self.subTest(case=label):
                before = self.snapshot(self.dune)

                response = self.send('patch', self.dune, data)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertEqual(self.snapshot(self.dune), before)

    def test_read_only_fields_in_patch_are_ignored(self):
        self.login(self.staff)
        before = self.snapshot(self.dune)

        response = self.send(
            'patch', self.dune,
            {
                'id': 9999,
                'average_rating': 1.0,
                'added_by': self.alice.id,
                'reviews': [],
                'pages': 500,
            },
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(Book.objects.filter(pk=9999).exists())
        after = self.snapshot(self.dune)
        # Only pages changed.
        self.assertEqual(after[5], 500)
        self.assertEqual(after[:5] + after[6:], before[:5] + before[6:])

    def test_a_write_touches_only_that_book(self):
        before = self.snapshot(self.earthsea)
        self.login(self.staff)

        self.send('patch', self.dune, {'title': 'Changed'})
        self.send('delete', self.messiah)

        self.assertEqual(self.snapshot(self.earthsea), before)

    # --- staff: PUT -------------------------------------------------------

    def test_staff_can_replace_a_book_with_put(self):
        self.login(self.staff)

        response = self.send(
            'put', self.dune,
            {
                'title': 'Dune (2nd edition)',
                'author_id': self.herbert.id,
                'category_ids': [self.scifi.id, self.fantasy.id],
                'publication_date': '1990-01-01',
                'isbn': '0201530821',
                'pages': 500,
            },
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.dune.refresh_from_db()
        self.assertEqual(self.dune.title, 'Dune (2nd edition)')
        self.assertEqual(self.dune.isbn, '9780201530827')
        self.assertEqual(self.dune.pages, 500)
        self.assertCountEqual(self.dune.categories.all(), [self.scifi, self.fantasy])

    def test_put_without_the_required_fields_is_rejected(self):
        self.login(self.staff)
        before = self.snapshot(self.dune)

        response = self.send('put', self.dune, {'title': 'Only a title'})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.snapshot(self.dune), before)

    # --- everyone else ----------------------------------------------------

    def test_guest_and_regular_user_cannot_change_a_staff_added_book(self):
        viewers = (
            ('guest', None, status.HTTP_401_UNAUTHORIZED),
            ('regular', self.alice, status.HTTP_403_FORBIDDEN),
        )
        for label, viewer, expected in viewers:
            for method in ('patch', 'put', 'delete'):
                with self.subTest(viewer=label, method=method):
                    self.client.force_authenticate(user=viewer)
                    before = self.snapshot(self.dune)

                    response = self.send(method, self.dune, {'title': 'Hacked'})

                    self.assertEqual(response.status_code, expected)
                    self.assertEqual(self.snapshot(self.dune), before)

    def test_a_regular_user_cannot_change_a_book_someone_else_added(self):
        book = make_book('Added By Alice', self.herbert, added_by=self.alice)
        bob = make_user('bob_03')
        self.login(bob)
        before = self.snapshot(book)

        for method in ('patch', 'put', 'delete'):
            with self.subTest(method=method):
                response = self.send(method, book, {'title': 'Hacked'})

                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(self.snapshot(book), before)

    def test_the_user_who_added_a_book_can_patch_it(self):
        book = make_book('Added By Alice', self.herbert, added_by=self.alice)
        self.login(self.alice)

        response = self.send('patch', book, {'isbn': '0306406152'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        book.refresh_from_db()
        self.assertEqual(book.isbn, '9780306406157')

    def test_the_user_who_added_a_book_still_cannot_put_or_delete_it(self):
        book = make_book('Added By Alice', self.herbert, added_by=self.alice)
        self.login(self.alice)
        before = self.snapshot(book)

        for method in ('put', 'delete'):
            with self.subTest(method=method):
                response = self.send(method, book, {'title': 'Replaced'})

                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(self.snapshot(book), before)

    def test_missing_book_is_404_for_staff(self):
        self.login(self.staff)
        for method in ('patch', 'put', 'delete'):
            with self.subTest(method=method):
                response = getattr(self.client, method)(
                    f'{BOOKS_URL}999999/', {'title': 'x'}, format='json'
                )

                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- deleting ---------------------------------------------------------

    def test_staff_can_delete_a_book(self):
        self.login(self.staff)

        response = self.send('delete', self.earthsea)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertIsNone(self.snapshot(self.earthsea))
        # The author, publisher and categories are not touched.
        self.assertTrue(Author.objects.filter(pk=self.le_guin.pk).exists())
        self.assertTrue(Category.objects.filter(pk=self.fantasy.pk).exists())

    def test_deleting_a_book_deletes_its_reviews(self):
        Review.objects.create(book=self.dune, user=self.alice, rating=4)
        self.login(self.staff)

        response = self.send('delete', self.dune)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(Review.objects.count(), 0)

    def test_a_book_on_a_shelf_cannot_be_deleted(self):
        Shelf.objects.create(user=self.alice, book=self.dune)
        self.login(self.staff)

        response = self.send('delete', self.dune)

        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertIn('detail', response.data)
        self.assertIsNotNone(self.snapshot(self.dune))
        self.assertEqual(Shelf.objects.count(), 1)

    def test_a_book_can_be_deleted_once_it_leaves_every_shelf(self):
        Shelf.objects.create(user=self.alice, book=self.dune)
        self.login(self.staff)
        Shelf.objects.all().delete()

        response = self.send('delete', self.dune)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)


class BookStatsTests(BookTestCase):
    """
    most-reviewed, most-wishlisted and top-rated: public, not paginated, at
    most 10 books, and ties are broken by id (newest first).
    Ids in the fixture go Dune < Messiah < Left Hand < Earthsea.
    """

    ENDPOINTS = ('most-reviewed', 'most-wishlisted', 'top-rated')

    def stats(self, name):
        return self.client.get(f'{BOOKS_URL}{name}/')

    def titles(self, response):
        return [book['title'] for book in response.data]

    def add_reviews(self, book, count):
        for i in range(count):
            reviewer = make_user(f'reviewer_{book.id}_{i}')
            Review.objects.create(book=book, user=reviewer, rating=3)

    def add_shelf_items(self, book, count):
        for i in range(count):
            owner = make_user(f'owner_{book.id}_{i}')
            Shelf.objects.create(user=owner, book=book)

    # --- all three --------------------------------------------------------

    def test_guest_can_read_every_stats_endpoint(self):
        for name in self.ENDPOINTS:
            with self.subTest(endpoint=name):
                response = self.stats(name)

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(len(response.data), 4)
                self.assertEqual(set(response.data[0]), BOOK_FIELDS)

    def test_stats_are_a_plain_list_not_a_paginated_page(self): 
        for name in self.ENDPOINTS:
            with self.subTest(endpoint=name):
                response = self.stats(name)

                self.assertIsInstance(response.data, list)

    def test_every_stats_endpoint_returns_at_most_ten_books(self):
        for i in range(8):
            make_book(f'Extra {i}', self.herbert)
        for name in self.ENDPOINTS:
            with self.subTest(endpoint=name):
                response = self.stats(name)

                self.assertEqual(len(response.data), 10)

    # --- top-rated --------------------------------------------------------

    def test_top_rated_is_ordered_by_average_rating(self):
        response = self.stats('top-rated')

        self.assertEqual(
            self.titles(response),
            ['The Left Hand of Darkness', 'Dune', 'Dune Messiah', 'A Wizard of Earthsea'],
        )

    def test_top_rated_breaks_ties_with_the_newest_book_first(self):
        newer = make_book('Also Five Stars', self.herbert, rating=5.0)

        response = self.stats('top-rated')

        self.assertEqual(
            self.titles(response)[:2], [newer.title, 'The Left Hand of Darkness']
        )

    def test_top_rated_cap_keeps_the_best_books(self):
        for i in range(10):
            make_book(f'Good {i}', self.herbert, rating=4.9)

        response = self.stats('top-rated')

        # The ten 4.9 books beat the fixture's 4.5, 3.0 and 0.0, but not 5.0.
        self.assertEqual(self.titles(response)[0], 'The Left Hand of Darkness')
        self.assertNotIn('Dune', self.titles(response))

    # --- most-reviewed ----------------------------------------------------

    def test_most_reviewed_is_ordered_by_number_of_reviews(self):
        self.add_reviews(self.dune, 3)
        self.add_reviews(self.left_hand, 1)

        response = self.stats('most-reviewed')

        self.assertEqual(
            self.titles(response)[:2], ['Dune', 'The Left Hand of Darkness']
        )

    def test_most_reviewed_breaks_ties_with_the_newest_book_first(self):
        self.add_reviews(self.dune, 2)
        self.add_reviews(self.messiah, 2)

        response = self.stats('most-reviewed')

        # Same count: Messiah has the higher id, so it comes first. The two
        # books without reviews follow, again newest first.
        self.assertEqual(
            self.titles(response),
            ['Dune Messiah', 'Dune', 'A Wizard of Earthsea',
             'The Left Hand of Darkness'],
        )

    # --- most-wishlisted --------------------------------------------------

    def test_most_wishlisted_is_ordered_by_number_of_shelf_items(self):
        self.add_shelf_items(self.left_hand, 3)
        self.add_shelf_items(self.dune, 1)

        response = self.stats('most-wishlisted')

        self.assertEqual(
            self.titles(response)[:2], ['The Left Hand of Darkness', 'Dune']
        )

    def test_most_wishlisted_breaks_ties_with_the_newest_book_first(self):
        self.add_shelf_items(self.dune, 2)
        self.add_shelf_items(self.messiah, 2)

        response = self.stats('most-wishlisted')

        self.assertEqual(self.titles(response)[:2], ['Dune Messiah', 'Dune'])