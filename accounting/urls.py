from django.urls import path

from . import views

app_name = "accounting"
urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("new/", views.new_trade, name="new"),
    path("customers/lookup/", views.lookup, name="lookup"),
    path("customers/<uuid:public_id>/", views.statement, name="statement"),
    path("uploads/", views.upload, name="upload"),
    path("trades/<str:code>/", views.trade_detail, name="trade"),
    path("trades/<str:code>/<str:action>/", views.trade_action, name="action"),
    path("trades/<str:code>/photos/<uuid:photo_id>/<str:variant>/", views.photo, name="photo"),
    path("reports/<str:section>/", views.report, name="report"),
    path("settings/", views.settings_page, name="settings"),
    path("settings/accounts/new/", views.account_edit, name="account-new"),
    path("settings/accounts/<int:pk>/", views.account_edit, name="account-edit"),
    path("settings/<str:action>/", views.setting_action, name="setting"),
]
