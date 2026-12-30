from django.urls import path

from django.views.generic import RedirectView

from . import attachments, counter_report_views, counter_views, views

app_name = "accounting"
urlpatterns = [
    path("attachments/<int:pk>/", attachments.download, name="attachment"),
    path("expenses/", counter_views.expenses, name="expenses"),
    path("", counter_views.dashboard, name="dashboard"),
    path("new/", RedirectView.as_view(url="/accounting/entry/sale/", query_string=True), name="new"),
    path("entry/<str:direction>/", counter_views.entry, name="entry"),
    path("review/<uuid:draft_id>/", counter_views.review, name="review"),
    path("documents/<int:pk>/", counter_views.detail, name="document"),
    path("documents/<int:pk>/edit/", counter_views.edit, name="edit"),
    path("documents/<int:pk>/receipt/", counter_views.receipt, name="document-receipt"),
    path("documents/<int:pk>/panel/", counter_views.panel, name="panel"),
    path("documents/<int:pk>/reverse/", counter_views.reversal, name="reversal"),
    path("log/", counter_views.log, name="log"),
    path("reports/", counter_report_views.report, name="reports"),
    path("pieces/search/", counter_views.piece_search, name="piece-search"),
    path("pieces/select/", counter_views.piece_picker, name="piece-picker"),
    path("pieces/select/<uuid:draft_id>/", counter_views.piece_picker_page, name="piece-picker-page"),
    path("club/lookup/", counter_views.customer_lookup, name="club-lookup"),
    path("legacy/", views.dashboard, name="legacy-dashboard"),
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
