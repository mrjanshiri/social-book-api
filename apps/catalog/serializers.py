from rest_framework import serializers
from .models import Author, Publisher, Category, Book
from .utils import normalize_isbn
from apps.reviews.serializers import ReviewSerializer
from rest_framework.validators import UniqueValidator


class ISBNField(serializers.CharField):
    """
    Normalizes the ISBN to a hyphen-free ISBN-13 *before* the field's
    validators run, so max_length and uniqueness are checked against the
    stored form, not against what the client typed.
    """

    def to_internal_value(self, data):
        value = super().to_internal_value(data)
        try:
            return normalize_isbn(value)
        except ValueError as e:
            raise serializers.ValidationError(str(e))

class AuthorSerializer(serializers.ModelSerializer):
    books = serializers.StringRelatedField(many=True, read_only=True)

    class Meta:
        model = Author
        fields = ['id', 'name', 'bio', 'birth_date', 'books']

class PublisherSerializer(serializers.ModelSerializer):
    books = serializers.StringRelatedField(many=True, read_only=True)

    class Meta:
        model = Publisher
        fields = ['id', 'name', 'address', 'books']

class CategorySerializer(serializers.ModelSerializer):
    books = serializers.StringRelatedField(many=True, read_only=True)

    class Meta:
        model = Category
        fields = ['id', 'name', 'books']


class BookSerializer(serializers.ModelSerializer):
    authors = serializers.StringRelatedField(many=True, read_only=True)
    publisher = serializers.StringRelatedField(read_only=True)
    categories = serializers.StringRelatedField(many=True, read_only=True)
    reviews = ReviewSerializer(many=True, read_only=True) 
    added_by = serializers.StringRelatedField(read_only=True)

    isbn = ISBNField(
        max_length=13,
        validators=[
            UniqueValidator(
                queryset=Book.objects.all(),
                message='A book with this ISBN already exists.',
            )
        ],
    )

    author_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Author.objects.all(),
        source='authors',
        write_only=True,
        allow_empty=False,
    )

    publisher_id = serializers.PrimaryKeyRelatedField(
        queryset=Publisher.objects.all(),
        source='publisher',
        write_only=True,
        required=False,
        allow_null=True,
    )
    category_ids = serializers.PrimaryKeyRelatedField(
        many=True,
        queryset=Category.objects.all(),
        source='categories',
        write_only=True
    )

    class Meta:
        model = Book
        fields = [
            'id', 'title', 'authors', 'publisher', 'categories', 'publication_date',
            'isbn', 'isbn_verified', 'pages', 'description', 'average_rating',
            'reviews', 'author_ids', 'publisher_id', 'category_ids', 'added_by',
        ]
        read_only_fields = ['average_rating', 'isbn_verified']
        # Optional in the model for ISBN imports, still required in the manual form.
        extra_kwargs = {
            'publication_date': {'required': True, 'allow_null': False},
            'pages': {'required': True, 'allow_null': False},
        }