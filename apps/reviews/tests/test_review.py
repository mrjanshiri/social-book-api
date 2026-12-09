import itertools
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.catalog.models import Author, Book
from apps.reviews.models import Review
from apps.reviews.serializers import ReviewSerializer

User = get_user_model()

# Assumes backend/urls.py mounts apps.reviews.urls and apps.catalog.urls under api/.
LIST_URL = '/api/reviews/'
BOOKS_URL = '/api/books/'
PASSWORD = 'S3cure-pass!'
REVIEW_FIELDS = {
    'id', 'user', 'user_id', 'book', 'book_id', 'rating', 'comment', 'created_at',
}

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


def make_review(user, book, rating=4, comment=''):
    return Review.objects.create(user=user, book=book, rating=rating, comment=comment)


def set_created_at(review, when):
    # auto_now_add only fires on insert, so update() can set it explicitly.
    Review.objects.filter(pk=review.pk).update(created_at=when)


def detail_url(review):
    return f'{LIST_URL}{review.id}/'


class ReviewTestCase(APITestCase):
    """
    Alice reviewed Book A (5) and Book B (2); Bob reviewed Book A (3).
    Book A therefore averages 4.0 and Book B 2.0. Staff and the superuser
    own no reviews. Nobody is logged in until a test calls login().
    """

    def setUp(self):
        self.alice = make_user('alice_01')
        self.bob = make_user('bob_02')
        self.staff = make_user('staff_03', is_staff=True)
        self.superuser = make_user('root_04', is_staff=True, is_superuser=True)
        self.book_a = make_book('Book A')
        self.book_b = make_book('Book B')
        self.alice_a = make_review(self.alice, self.book_a, 5, 'alice on A')
        self.bob_a = make_review(self.bob, self.book_a, 3, 'bob on A')
        self.alice_b = make_review(self.alice, self.book_b, 2, 'alice on B')

    def login(self, user):
        self.client.force_authenticate(user=user)

    def average(self, book):
        return Book.objects.values_list('average_rating', flat=True).get(pk=book.pk)



class ReviewCreateTests(APITestCase):
    """A logged-in user (alice_01) reviewing a book."""

    def setUp(self):
        self.user = make_user('alice_01')
        self.other = make_user('bob_02')
        self.book = make_book('Dune')
        self.client.force_authenticate(user=self.user)

    def add(self, **payload):
        payload.setdefault('book_id', self.book.id)
        payload.setdefault('rating', 4)
        return self.client.post(LIST_URL, payload, format='json')

    def post_raw(self, payload):
        return self.client.post(LIST_URL, payload, format='json')

    def test_authenticated_user_can_create_a_review(self):
        response = self.add(comment='Loved it')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        review = Review.objects.get()
        self.assertEqual(review.user, self.user)
        self.assertEqual(review.book, self.book)
        self.assertEqual(review.rating, 4)
        self.assertEqual(review.comment, 'Loved it')
        self.assertEqual(set(response.data), REVIEW_FIELDS)
        self.assertEqual(response.data['user_id'], self.user.id)
        self.assertEqual(response.data['book_id'], self.book.id)

    def test_anonymous_cannot_create(self):
        self.client.force_authenticate(user=None)

        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(Review.objects.count(), 0)

    def test_user_comes_from_the_request_not_the_body(self):
        response = self.add(user_id=self.other.id, user=self.other.username)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Review.objects.get().user, self.user)
        self.assertEqual(response.data['user_id'], self.user.id)

    def test_server_fields_in_body_are_ignored(self):
        before = timezone.now()

        response = self.add(id=9999, created_at='2000-01-01T00:00:00Z')

        after = timezone.now()
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        review = Review.objects.get()
        self.assertNotEqual(review.pk, 9999)
        self.assertTrue(before <= review.created_at <= after)

    def test_comment_is_optional(self):
        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Review.objects.get().comment, '')

    def test_blank_comment_is_allowed(self):
        response = self.add(comment='')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)  

    def test_rating_boundaries_are_accepted(self):
        for rating in (1, 5):
            with self.subTest(rating=rating):
                book = make_book(f'Book for rating {rating}')

                response = self.add(book_id=book.id, rating=rating)

                self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_invalid_rating_is_rejected(self):
        for bad_rating in (0, 6, -1, 'abc', None):
            with self.subTest(rating=bad_rating):
                response = self.add(rating=bad_rating)

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn('rating', response.data)
                self.assertEqual(Review.objects.count(), 0)

    def test_missing_rating_is_rejected(self):
        response = self.post_raw({'book_id': self.book.id})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('rating', response.data)
        self.assertEqual(Review.objects.count(), 0)

    def test_missing_book_id_is_rejected(self):
        response = self.post_raw({'rating': 4})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('book_id', response.data)
        self.assertEqual(Review.objects.count(), 0)

    def test_nonexistent_book_id_is_rejected(self):
        response = self.add(book_id=999999)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('book_id', response.data)
        self.assertEqual(Review.objects.count(), 0)

    def test_non_numeric_book_id_is_rejected(self):
        response = self.add(book_id='abc')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('book_id', response.data)
        self.assertEqual(Review.objects.count(), 0)

    def test_duplicate_review_is_rejected(self):
        make_review(self.user, self.book, rating=3)

        response = self.add(rating=5)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('book_id', response.data)
        self.assertEqual(Review.objects.count(), 1)
        self.assertEqual(Review.objects.get().rating, 3)

    def test_two_users_can_review_the_same_book(self):
        make_review(self.other, self.book)

        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Review.objects.filter(book=self.book).count(), 2)

    def test_one_user_can_review_different_books(self):
        make_review(self.user, make_book('Another Book'))

        response = self.add()

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Review.objects.filter(user=self.user).count(), 2)

    def test_race_on_duplicate_returns_400_not_500(self):
        # Our request passes the "already reviewed?" check, then another
        # request commits its row before our INSERT runs. The DB constraint
        # fires and perform_create must turn it into a clean 400.
        original_validate = ReviewSerializer.validate

        def validate_then_lose_the_race(serializer, attrs):
            result = original_validate(serializer, attrs)
            make_review(self.user, self.book, rating=1)
            return result

        with mock.patch.object(ReviewSerializer, 'validate', validate_then_lose_the_race):
            response = self.add()

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('book_id', response.data)
        self.assertEqual(Review.objects.count(), 1)


class ReviewReadTests(ReviewTestCase):
    def ids(self, response):
        return [item['id'] for item in response.data['results']]

    # --- who can read -----------------------------------------------------

    def test_guest_can_list_reviews(self):
        response = self.client.get(LIST_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['count'], 3)

    def test_guest_can_open_a_review(self):
        response = self.client.get(detail_url(self.alice_a))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['id'], self.alice_a.id)

    def test_everyone_sees_everyones_reviews(self):
        # Reviews are public, unlike a shelf: nothing is scoped to the caller.
        self.login(self.bob)

        listing = self.client.get(LIST_URL)
        detail = self.client.get(detail_url(self.alice_a))

        self.assertEqual(listing.data['count'], 3)
        self.assertEqual(detail.status_code, status.HTTP_200_OK)

    def test_missing_review_is_404(self):
        response = self.client.get(f'{LIST_URL}999999/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_non_numeric_id_is_404(self):  
        response = self.client.get(f'{LIST_URL}abc/')

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- response shape and order ----------------------------------------

    def test_response_shape(self):
        response = self.client.get(detail_url(self.alice_a))

        self.assertEqual(set(response.data), REVIEW_FIELDS)
        self.assertEqual(response.data['user'], 'alice_01')
        self.assertEqual(response.data['user_id'], self.alice.id)
        self.assertEqual(response.data['book'], 'Book A')
        self.assertEqual(response.data['book_id'], self.book_a.id)
        self.assertEqual(response.data['rating'], 5)
        self.assertEqual(response.data['comment'], 'alice on A')

    def test_newest_review_comes_first(self):
        now = timezone.now()
        set_created_at(self.alice_a, now - timedelta(days=3))
        set_created_at(self.bob_a, now - timedelta(days=2))
        set_created_at(self.alice_b, now - timedelta(days=1))

        response = self.client.get(LIST_URL)

        self.assertEqual(
            self.ids(response), [self.alice_b.id, self.bob_a.id, self.alice_a.id]
        )

    def test_reviews_with_the_same_time_are_ordered_by_id_descending(self):
        same_time = timezone.now()
        for review in (self.alice_a, self.bob_a, self.alice_b):
            set_created_at(review, same_time)

        response = self.client.get(LIST_URL)

        expected = sorted(
            [self.alice_a.id, self.bob_a.id, self.alice_b.id], reverse=True
        )
        self.assertEqual(self.ids(response), expected)

    # --- filters ----------------------------------------------------------

    def test_filter_by_book(self):
        response = self.client.get(LIST_URL, {'book': self.book_a.id})

        self.assertCountEqual(self.ids(response), [self.alice_a.id, self.bob_a.id])
        self.assertEqual(response.data['count'], 2)

    def test_filter_by_user(self):
        response = self.client.get(LIST_URL, {'user': self.alice.id})

        self.assertCountEqual(self.ids(response), [self.alice_a.id, self.alice_b.id])

    def test_filter_by_rating(self):
        response = self.client.get(LIST_URL, {'rating': 3})

        self.assertEqual(self.ids(response), [self.bob_a.id])

    def test_filters_combine(self):
        both = self.client.get(
            LIST_URL, {'book': self.book_a.id, 'user': self.alice.id}
        )
        none = self.client.get(
            LIST_URL, {'book': self.book_b.id, 'user': self.bob.id}
        )

        self.assertEqual(self.ids(both), [self.alice_a.id])
        self.assertEqual(none.data['results'], [])

    def test_unknown_ids_return_an_empty_list(self):
        for param in ('book', 'user'):
            with self.subTest(param=param):
                response = self.client.get(LIST_URL, {param: 999999})

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertEqual(response.data['results'], [])

    def test_invalid_filter_values_return_400(self):
        for param in ('book', 'user', 'rating'):
            with self.subTest(param=param):
                response = self.client.get(LIST_URL, {param: 'abc'})

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    # --- number of queries ------------------------------------------------

    def test_list_query_count_does_not_grow_with_review_count(self):
        # Each review shows its user and book. Without select_related every
        # extra review would add queries.
        def add_reviews(count):
            for _ in range(count):
                reviewer = make_user(f'extra_{User.objects.count()}')
                make_review(reviewer, self.book_b)

        def count_queries():
            with CaptureQueriesContext(connection) as queries:
                response = self.client.get(LIST_URL, {'book': self.book_b.id})
            self.assertEqual(response.status_code, status.HTTP_200_OK)
            return len(queries), len(response.data['results'])

        few_queries, few_items = count_queries()
        add_reviews(3)
        many_queries, many_items = count_queries()

        # Guard: the second run really did return more reviews.
        self.assertGreater(many_items, few_items)
        self.assertEqual(many_queries, few_queries)



class ReviewWriteTests(ReviewTestCase):
    """
    Changing and deleting reviews. Reviews are not scoped to the caller, so a
    stranger finds Alice's review and is refused with 403 (a shelf would 404).
    """

    def send(self, method, review, data=None):
        url = detail_url(review)
        if method == 'delete':
            return self.client.delete(url)
        return getattr(self.client, method)(url, data or {}, format='json')

    def snapshot(self, review):
        # Everything a write could change; None once the row is gone.
        return (
            Review.objects.filter(pk=review.pk)
            .values_list('user_id', 'book_id', 'rating', 'comment', 'created_at')
            .first()
        )

    # --- the owner --------------------------------------------------------

    def test_owner_can_patch_rating_and_comment(self):
        self.login(self.alice)

        response = self.send(
            'patch', self.alice_a, {'rating': 2, 'comment': 'changed my mind'}
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['rating'], 2)
        self.alice_a.refresh_from_db()
        self.assertEqual(self.alice_a.rating, 2)
        self.assertEqual(self.alice_a.comment, 'changed my mind')

    def test_patching_only_the_comment_keeps_the_rating(self):
        self.login(self.alice)

        response = self.send('patch', self.alice_a, {'comment': 'new text'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.alice_a.refresh_from_db()
        self.assertEqual(self.alice_a.rating, 5)
        self.assertEqual(self.alice_a.comment, 'new text')

    def test_comment_can_be_cleared(self):  
        self.login(self.alice)

        response = self.send('patch', self.alice_a, {'comment': ''})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.alice_a.refresh_from_db()
        self.assertEqual(self.alice_a.comment, '')

    def test_owner_can_delete_the_review(self):
        self.login(self.alice)

        response = self.send('delete', self.alice_a)

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertIsNone(self.snapshot(self.alice_a))
        # The book itself is not touched.
        self.assertTrue(Book.objects.filter(pk=self.book_a.pk).exists())

    def test_a_write_touches_only_that_review(self):
        bob_before = self.snapshot(self.bob_a)
        self.login(self.alice)

        self.send('patch', self.alice_a, {'rating': 1})
        self.send('delete', self.alice_b)

        self.assertEqual(self.snapshot(self.bob_a), bob_before)

    # --- everyone else ----------------------------------------------------

    def test_only_the_owner_can_patch(self):
        viewers = (
            ('regular stranger', self.bob),
            ('staff', self.staff),
            ('superuser', self.superuser),
        )
        for label, viewer in viewers:
            with self.subTest(viewer=label):
                before = self.snapshot(self.alice_a)
                self.login(viewer)

                response = self.send(
                    'patch', self.alice_a, {'rating': 1, 'comment': 'hacked'}
                )

                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(self.snapshot(self.alice_a), before)

    def test_regular_stranger_cannot_delete(self):
        self.login(self.bob)

        response = self.send('delete', self.alice_a)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIsNotNone(self.snapshot(self.alice_a))

    def test_staff_and_superuser_can_delete_for_moderation(self):
        for label, viewer in (('staff', self.staff), ('superuser', self.superuser)):
            with self.subTest(viewer=label):
                review = make_review(self.alice, make_book(f'Moderated by {label}'))
                self.login(viewer)

                response = self.send('delete', review)

                self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
                self.assertIsNone(self.snapshot(review))

    def test_anonymous_cannot_patch_or_delete(self):
        before = self.snapshot(self.alice_a)
        for method in ('patch', 'delete'):
            with self.subTest(method=method):
                response = self.send(method, self.alice_a, {'rating': 1})

                self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
                self.assertEqual(self.snapshot(self.alice_a), before)

    def test_missing_review_is_404(self):
        self.login(self.alice)
        for method in ('patch', 'delete'):
            with self.subTest(method=method):
                url = f'{LIST_URL}999999/'
                if method == 'delete':
                    response = self.client.delete(url)
                else:
                    response = self.client.patch(url, {'rating': 1}, format='json')

                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    def test_non_numeric_id_is_404(self):
        self.login(self.alice)
        for method in ('patch', 'delete'):
            with self.subTest(method=method):
                response = getattr(self.client, method)(f'{LIST_URL}abc/')

                self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    # --- fields that can't be changed ------------------------------------

    def test_put_is_not_allowed(self):
        self.login(self.alice)
        before = self.snapshot(self.alice_a)

        response = self.send(
            'put', self.alice_a,
            {'book_id': self.book_a.id, 'rating': 1, 'comment': 'replaced'},
        )

        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertEqual(self.snapshot(self.alice_a), before)

    def test_changing_book_id_is_rejected(self):
        book_c = make_book('Book C')  # neither A nor B, so no unique clash
        self.login(self.alice)
        before = self.snapshot(self.alice_a)

        response = self.send('patch', self.alice_a, {'book_id': book_c.id})

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('book_id', response.data)
        self.assertEqual(self.snapshot(self.alice_a), before)

    def test_resending_the_same_book_id_is_rejected(self):
        # Depends on ReviewSerializer.update rejecting only a real change.
        # If yours rejects any book_id, expect 400 here instead.
        self.login(self.alice)

        response = self.send(
            'patch', self.alice_a, {'book_id': self.book_a.id, 'rating': 4}
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.alice_a.refresh_from_db()
        self.assertEqual(self.alice_a.book, self.book_a)
        self.assertEqual(self.alice_a.rating, 4)

    def test_invalid_rating_in_patch_is_rejected(self):
        self.login(self.alice)
        for bad_rating in (0, 6, 'abc', None):
            with self.subTest(rating=bad_rating):
                before = self.snapshot(self.alice_a)


                response = self.send('patch', self.alice_a, {'rating': bad_rating})

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn('rating', response.data)
                self.assertEqual(self.snapshot(self.alice_a), before)

    def test_ownership_and_server_fields_in_patch_are_ignored(self):
        self.login(self.alice)
        user_id, book_id, _, comment, created_at = self.snapshot(self.alice_a)

        response = self.send(
            'patch', self.alice_a,
            {
                'rating': 2,
                'user_id': self.bob.id,
                'user': 'bob_02',
                'id': 9999,
                'created_at': '2000-01-01T00:00:00Z',
            },
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        # Only the rating changed.
        self.assertEqual(
            self.snapshot(self.alice_a), (user_id, book_id, 2, comment, created_at)
        )
        self.assertFalse(Review.objects.filter(pk=9999).exists())


class BookRatingTests(ReviewTestCase):
    """Book.average_rating must follow every change to its reviews."""

    def post_review(self, user, book, rating):
        self.login(user)
        return self.client.post(
            LIST_URL, {'book_id': book.id, 'rating': rating}, format='json'
        )

    def test_fixture_averages_are_in_place(self):
        # Sanity check: the review signals are wired up.
        self.assertAlmostEqual(self.average(self.book_a), 4.0)
        self.assertAlmostEqual(self.average(self.book_b), 2.0)

    def test_a_book_without_reviews_averages_zero(self):
        book = make_book('Nobody Read This')

        self.assertEqual(self.average(book), 0.0)

    def test_creating_a_review_updates_the_average(self):
        carol = make_user('carol_05')

        response = self.post_review(carol, self.book_a, 1)

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertAlmostEqual(self.average(self.book_a), 3.0)  # (5 + 3 + 1) / 3

    def test_average_is_visible_through_the_books_endpoint(self):
        self.post_review(make_user('carol_05'), self.book_a, 1)

        response = self.client.get(f'{BOOKS_URL}{self.book_a.id}/')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertAlmostEqual(response.data['average_rating'], 3.0)

    def test_editing_a_rating_updates_the_average(self):
        self.login(self.alice)

        self.client.patch(detail_url(self.alice_a), {'rating': 1}, format='json')

        self.assertAlmostEqual(self.average(self.book_a), 2.0)  # (1 + 3) / 2

    def test_editing_only_the_comment_keeps_the_average(self):
        self.login(self.alice)

        self.client.patch(detail_url(self.alice_a), {'comment': 'x'}, format='json')

        self.assertAlmostEqual(self.average(self.book_a), 4.0)

    def test_deleting_a_review_updates_the_average(self):
        self.login(self.alice)

        self.client.delete(detail_url(self.alice_a))

        self.assertAlmostEqual(self.average(self.book_a), 3.0)  # only Bob's 3 is left

    def test_deleting_the_last_review_resets_the_average_to_zero(self):
        self.login(self.alice)

        self.client.delete(detail_url(self.alice_b))

        self.assertEqual(self.average(self.book_b), 0.0)

    def test_staff_deleting_a_review_updates_the_average(self):
        self.login(self.staff)

        response = self.client.delete(detail_url(self.bob_a))

        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertAlmostEqual(self.average(self.book_a), 5.0)

    def test_deleting_a_user_updates_the_average(self):
        # Reviews disappear through a cascade here, without Review.delete()
        # ever being called. (The API path is covered in the users tests.)
        self.bob.delete()

        self.assertAlmostEqual(self.average(self.book_a), 5.0)
        self.assertAlmostEqual(self.average(self.book_b), 2.0)

    def test_changes_to_one_book_do_not_touch_another(self):
        self.login(self.bob)

        self.client.patch(detail_url(self.bob_a), {'rating': 1}, format='json')

        self.assertAlmostEqual(self.average(self.book_a), 3.0)  # (5 + 1) / 2
        self.assertAlmostEqual(self.average(self.book_b), 2.0)

    def test_rejected_requests_do_not_change_the_averages(self):
        before = (self.average(self.book_a), self.average(self.book_b))
        attempts = [
            ('anonymous patch', None, 'patch', {'rating': 1}),
            ('stranger patch', self.bob, 'patch', {'rating': 1}),
            ('stranger delete', self.bob, 'delete', None),
            ('invalid rating', self.alice, 'patch', {'rating': 9}),
        ]
        for label, viewer, method, data in attempts:
            with self.subTest(attempt=label):
                self.client.force_authenticate(user=viewer)
                url = detail_url(self.alice_a)
                if method == 'delete':
                    response = self.client.delete(url)
                else:
                    response = self.client.patch(url, data, format='json')

                self.assertGreaterEqual(response.status_code, 400)
                self.assertEqual(
                    (self.average(self.book_a), self.average(self.book_b)), before
                )

    def test_a_rejected_duplicate_does_not_change_the_average(self):
        before = self.average(self.book_a)

        response = self.post_review(self.alice, self.book_a, 1)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.average(self.book_a), before)