from django.urls import path

from . import views

app_name = "minutes"

urlpatterns = [
    path("", views.meetings, name="meetings"),
    path("standing-agenda/", views.standing, name="standing"),
    path("search/", views.search, name="search"),
    path("actions/", views.actions, name="actions"),
    path("actions/<int:pk>/status/", views.action_done, name="action_done"),
    path("actions/<int:pk>/delete/", views.action_delete, name="action_delete"),
    path("items/<int:pk>/save/", views.item_save, name="item_save"),
    path("items/<int:pk>/move/", views.item_move, name="item_move"),
    path("items/<int:pk>/delete/", views.item_delete, name="item_delete"),
    # What every logged-in member can read.
    path("minutes/", views.published, name="published"),
    path("minutes/<int:pk>/", views.published_meeting, name="published_meeting"),
    path("<int:pk>/", views.meeting, name="meeting"),
    path("<int:pk>/history/", views.meeting_history, name="history"),
    path("<int:pk>/publish/", views.meeting_publish, name="meeting_publish"),
    path("<int:pk>/print/", views.meeting_print, name="print"),
    path("<int:pk>/details/", views.meeting_edit, name="meeting_edit"),
    path("<int:pk>/status/", views.meeting_status, name="meeting_status"),
    path("<int:pk>/delete/", views.meeting_delete, name="meeting_delete"),
    path("<int:pk>/items/add/", views.items_add, name="items_add"),
    path("<int:pk>/actions/add/", views.action_add, name="action_add"),
]
