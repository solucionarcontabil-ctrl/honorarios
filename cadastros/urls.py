from django.urls import path

from . import views

urlpatterns = [
    path("cadastros/<int:cid>/fornecedores/", views.fornecedores, name="fornecedores"),
    path("cadastros/<int:cid>/fornecedores/novo/", views.fornecedor_form, name="fornecedor_novo"),
    path("cadastros/<int:cid>/fornecedores/<int:pk>/", views.fornecedor_form, name="fornecedor"),
    path("cadastros/<int:cid>/produtos/", views.produtos, name="produtos"),
    path("cadastros/<int:cid>/produtos/novo/", views.produto_form, name="produto_novo"),
    path("cadastros/<int:cid>/produtos/<int:pk>/", views.produto_form, name="produto"),
]
urlpatterns.append(path("cadastros/importar-phoenix/", views.importar_phoenix, name="importar_phoenix"))
