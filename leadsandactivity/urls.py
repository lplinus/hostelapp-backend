from django.urls import path
from .views import VisitorLocationAPIView, VisitorActivityLogAPIView

app_name = "leadsandactivity"

urlpatterns = [
    path("location/", VisitorLocationAPIView.as_view(), name="visitor-location"),
    path("activity/", VisitorActivityLogAPIView.as_view(), name="visitor-activity"),
]
