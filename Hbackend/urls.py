"""
URL configuration for Hbackend project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from decouple import config
import mimetypes
from drf_spectacular.views import (
    SpectacularAPIView,
    SpectacularSwaggerView,
    SpectacularRedocView,
)

# Admin Customization
admin.site.site_header = "hostelin"
admin.site.site_title = "myhostel admin"
admin.site.index_title = "Welcome to myhostel admin Portal"

_original_get_app_list = admin.site.get_app_list


def _custom_get_app_list(request, app_label=None):
    app_list = _original_get_app_list(request, app_label)
    # Order requested:
    # 1. User table (accounts)
    # 2. Guest profiles (guestprofile)
    # 3. Hotels (hotels)
    # 4. Vacation rentals (vacanationrentals)
    # 5. Hostel (hostels)
    # 6. Hostel Booking (bookings)
    # 7. Reviews (reviews - directly below Hostel Booking)
    priority_order = {
        "accounts": 1,
        "guestprofile": 2,
        "hotels": 3,
        "vacanationrentals": 4,
        "hostels": 5,
        "bookings": 6,
        "reviews": 7,
    }
    return sorted(
        app_list,
        key=lambda app: (priority_order.get(app["app_label"], 100), app["name"].lower())
    )


admin.site.get_app_list = _custom_get_app_list

ADMIN_URL = config("ADMIN_URL", default="admin/").lstrip("/")
if not ADMIN_URL.endswith("/"):
    ADMIN_URL += "/"

urlpatterns = [
    path(ADMIN_URL, admin.site.urls),
    # App URLs
    path("api/auth/", include("accounts.auth_urls")),
    path("api/accounts/", include("accounts.urls")),
    path("api/amenities/", include("amenities.urls")),
    path("api/locations/", include("locations.urls")),
    path("api/hostels/", include("hostels.urls")),
    path("api/rooms/", include("rooms.urls")),
    path("api/bookings/", include("bookings.urls")),
    path("api/reviews/", include("reviews.urls")),
    path("api/payments/", include("payments.urls")),
    path("api/seo/", include("seo.urls")),
    path("api/cms/", include("cms.urls")),
    path("api/blog/", include("blog.urls")),
    path("api/publicpages/", include("publicpages.urls")),
    path("api/matching/", include("matching.urls")),
    path("api/notifications/", include("notifications.urls")),
    path("api/adsense/",include("adsense.urls")),
    path(
        "api/dashboard/stats/",
        __import__(
            "accounts.views.user_views", fromlist=["DashboardStatsView"]
        ).DashboardStatsView.as_view(),
        name="dashboard_stats",
    ),
    path(
        "api/dashboard/all-bookings/",
        __import__(
            "accounts.views.user_views", fromlist=["OwnerAllBookingsView"]
        ).OwnerAllBookingsView.as_view(),
        name="dashboard_all_bookings",
    ),
    path(
        "api/users/me/",
        __import__(
            "accounts.views.user_views", fromlist=["UserMeView"]
        ).UserMeView.as_view(),
        name="user_me",
    ),

    #marketplace
    path("api/marketplace/", include("marketplace.urls")),
    path("api/orders/", include("orders.urls")),
    path("api/vendors/", include("vendors.urls")),
    path("api/hostelservices/", include("hostelservices.urls")),
    path("api/ai/", include("AI.urls")),

    # hotels & vacation rentals
    path("api/hotels/", include("hotels.urls")),
    path("api/vacanationrentals/", include("vacanationrentals.urls")),
    path("api/liveoperations/", include("liveoperations.urls")),
    path("api/financials/", include("financials.urls")),
    path("api/leads/", include("leadsandactivity.urls")),

    # guest profile
    path("api/guestprofile/", include("guestprofile.urls")),

    # superadmin
    path("api/admin/", include("superadmin.urls")),
    path("api/superadmin/", include("superadmin.urls")),

    # maps & geolocation
    path("api/maps/", include("maps.urls")),
]
if settings.DEBUG:
    urlpatterns += [
        # DRF Spectacular schema (only exposed when DEBUG=True)
        path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
        path(
            "api/schema/swagger-ui/",
            SpectacularSwaggerView.as_view(url_name="schema"),
            name="swagger-ui",
        ),
        path(
            "api/schema/redoc/",
            SpectacularRedocView.as_view(url_name="schema"),
            name="redoc",
        ),
    ]
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
