from django.db import models
from django.conf import settings

class Author(models.Model):
    name = models.CharField(max_length=100)
    bio = models.TextField(blank=True)
    birth_date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ['name', 'id']

    def __str__(self):
        return self.name

class Publisher(models.Model):
    name = models.CharField(max_length=100)
    address = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['name', 'id']

    def __str__(self):
        return self.name

class Category(models.Model):
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        ordering = ['name', 'id']

    def __str__(self):
        return self.name


class BookAuthor(models.Model):
    book = models.ForeignKey('Book', on_delete=models.CASCADE)
    author = models.ForeignKey(Author, on_delete=models.PROTECT)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['book', 'author'], name='unique_book_author')
        ]



class Book(models.Model):
    title = models.CharField(max_length=200)
    authors = models.ManyToManyField(Author, through='BookAuthor', related_name='books')
    publisher = models.ForeignKey(Publisher, on_delete=models.SET_NULL, null=True, blank=True, related_name='books')
    categories = models.ManyToManyField(Category, blank=True, related_name='books')
    publication_date = models.DateField(null=True, blank=True)
    isbn = models.CharField(max_length=13, unique=True, help_text='13-digit ISBN')
    isbn_verified = models.BooleanField(default=False)
    pages = models.PositiveIntegerField(null=True, blank=True)
    description = models.TextField(blank=True)
    average_rating = models.FloatField(default=0.0)
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.SET_NULL,null=True,blank=True,related_name='added_books',)

    class Meta:
        ordering = ['title', 'id']

    def __str__(self):
        return self.title

    def update_average_rating(self):
        reviews = self.reviews.all()
        if reviews.exists():
            self.average_rating = sum([r.rating for r in reviews]) / reviews.count()
        else:
            self.average_rating = 0.0
        self.save(update_fields=['average_rating'])



