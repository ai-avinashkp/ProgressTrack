from django.contrib import admin

from .models import UpdateReview


@admin.register(UpdateReview)
class UpdateReviewAdmin(admin.ModelAdmin):
    list_display = ["update", "reviewer", "decision", "reviewed_at"]
    list_filter = ["decision", "reviewed_at"]
    search_fields = ["reviewer__email", "update__task__title"]
    autocomplete_fields = ["update", "reviewer"]
    readonly_fields = ["comment_html", "created_at", "updated_at"]
