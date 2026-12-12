from django.urls import path, include
from rest_framework.routers import DefaultRouter
from .views import (
    FinancialTransactionViewSet,
    PayoutBatchViewSet,
    GstInvoiceViewSet,
    PropertyExpenseViewSet,
    HotelExpenseViewSet,
    VacationExpenseViewSet,
    FinancialsOverviewView,
    HotelFinancialsOverviewView,
    VacationFinancialsOverviewView,
)

router = DefaultRouter()
router.register(r"transactions", FinancialTransactionViewSet, basename="financial-transactions")
router.register(r"payouts", PayoutBatchViewSet, basename="financial-payouts")
router.register(r"invoices", GstInvoiceViewSet, basename="financial-invoices")
router.register(r"expenses", PropertyExpenseViewSet, basename="financial-expenses")
router.register(r"hotels/expenses", HotelExpenseViewSet, basename="hotel-financial-expenses")
router.register(r"vacation-rentals/expenses", VacationExpenseViewSet, basename="vacation-financial-expenses")

urlpatterns = [
    path("overview/", FinancialsOverviewView.as_view(), name="financials-overview"),
    path("hotels/overview/", HotelFinancialsOverviewView.as_view(), name="hotel-financials-overview"),
    path("vacation-rentals/overview/", VacationFinancialsOverviewView.as_view(), name="vacation-financials-overview"),
    path("", include(router.urls)),
]
