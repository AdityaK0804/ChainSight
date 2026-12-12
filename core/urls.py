"""Core app URL configuration."""
from django.urls import path
from django.views.generic import RedirectView
from . import operations, views

urlpatterns = [
    path('health/', views.health, name='health'),
    path('team/', operations.team, name='team'),
    path('locations/', operations.locations, name='locations'),
    path('orders/<int:pk>/message/', operations.supplier_message, name='supplier_message'),
    path('', views.landing_view, name='landing'),
    path('demo/', views.demo_view, name='demo'),
    path('orders/<int:pk>/receive/', views.receive_order, name='receive'),
    path('orders/', views.orders_view, name='orders'),
    path('manage/<str:kind>/', views.edit_record, name='add'),
    path('manage/<str:kind>/<int:pk>/', views.edit_record, name='edit'),
    path('accounts/signup/', RedirectView.as_view(pattern_name='signup_step1')),
    path('report.csv', views.export_report, name='export_report'),
    path('dashboard/', views.dashboard_view, name='dashboard'),
    path('products/', views.products_view, name='products'),
    path('suppliers/', views.suppliers_view, name='suppliers'),
    path('alerts/', views.alerts_view, name='alerts'),
    path('upload/', views.upload_view, name='upload'),
    path('insights/', views.insights_view, name='insights'),
    path('retrain/', views.retrain_models_view, name='retrain_models'),
    path('signup/', views.signup_step1_view, name='signup_step1'),
    path('signup/step2/', views.signup_step2_view, name='signup_step2'),
    path('run-forecast/', views.run_forecast_view, name='run_forecast'),
    path('login/', RedirectView.as_view(url='/accounts/login/', permanent=False), name='login'),
]
