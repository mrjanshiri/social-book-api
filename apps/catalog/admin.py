from django.contrib import admin
from .models import Author, Publisher, Category, Book

# Register your models here.

admin.site.register(Author)
admin.site.register(Publisher)
admin.site.register(Category)


class BookAuthorInline(admin.TabularInline):
    model = Book.authors.through
    extra = 0
    min_num = 1
    validate_min = True


@admin.register(Book)
class BookAdmin(admin.ModelAdmin):
    inlines = [BookAuthorInline]
    filter_horizontal = ['categories']