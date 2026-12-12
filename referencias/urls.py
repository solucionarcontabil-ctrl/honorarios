from django.urls import path

from . import views

urlpatterns = [
    path("referencias/", views.tabelas, name="referencias"),
    path("referencias/busca/<str:chave>/", views.busca, name="referencias_busca"),
]
