from rest_framework import viewsets
from rest_framework.exceptions import ValidationError
from .models import Shelf
from .serializers import ShelfSerializer
from .permissions import IsShelfOwnerOrReadOnly
from django.db import transaction, IntegrityError
from django.http import Http404
from drf_spectacular.utils import OpenApiParameter, extend_schema, extend_schema_view

# Largest id the database can store (SQLite INTEGER, PostgreSQL bigint).
# Anything outside 1..MAX_ID cannot match a row, and a huge value can make
# the database driver raise instead of returning nothing.
MAX_ID = 2**63 - 1


def parse_id(raw):
    """Return raw as an int id, or None if it can't be a real id."""
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if 1 <= value <= MAX_ID else None


book_id_param = OpenApiParameter('book_id', int, OpenApiParameter.PATH)


@extend_schema_view(
    retrieve=extend_schema(parameters=[book_id_param]),
    partial_update=extend_schema(parameters=[book_id_param]),
    destroy=extend_schema(parameters=[book_id_param]),
)
class ShelfViewSet(viewsets.ModelViewSet):
    serializer_class = ShelfSerializer
    permission_classes = [IsShelfOwnerOrReadOnly]
    lookup_field = 'book_id'
    http_method_names = ['get', 'post', 'patch', 'delete', 'head', 'options']


    def get_queryset(self):
        # NOTE Intentional: viewing another user's shelf (list or detail)
        # always requires an explicit ?user=<id>. No implicit fallback.
        request_user = self.request.user
        user_param = self.request.query_params.get('user')
        status_param = self.request.query_params.get('status')
        if user_param:
            user_id = parse_id(user_param)
            if user_id is None:
                raise ValidationError({"user": "Must be a valid integer id."})

            queryset = Shelf.objects.filter(user_id=user_id)
            if not request_user.is_authenticated or request_user.id != user_id:
                queryset = queryset.filter(is_private=False)
        elif request_user.is_authenticated:
            queryset = Shelf.objects.filter(user=request_user)
        else:
            raise ValidationError({
                "detail": "Log in to see your own shelf, or add ?user=<id> to view someone else's public shelf."
            })

        if status_param:
            valid_statuses = [choice[0] for choice in Shelf.STATUS_CHOICES]
            if status_param not in valid_statuses:
                raise ValidationError({"status": f"Must be one of: {', '.join(valid_statuses)}."})
            queryset = queryset.filter(status=status_param)

        return queryset.select_related(
            'user', 'book', 'book__publisher'
        ).prefetch_related('book__authors', 'book__categories')

    def get_object(self):
        # The URL accepts any text; something that can't be an id can't match.
        if parse_id(self.kwargs[self.lookup_url_kwarg or self.lookup_field]) is None:
            raise Http404
        return super().get_object()

    def perform_create(self, serializer):
        try:
            with transaction.atomic():
                serializer.save(user=self.request.user)
        except IntegrityError:
            raise ValidationError({"book_id": "This book is already on your shelf."})