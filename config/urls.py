from django.contrib import admin
from django.urls import include, path

from schedule.views import EmailCodeView

urlpatterns = [
    path('admin/', admin.site.urls),
    # 要放在 allauth.urls 前面才會取代它的驗證碼頁
    path('accounts/confirm-email/', EmailCodeView.as_view(), name='account_email_verification_sent'),
    path('accounts/', include('allauth.urls')),
    path('', include('schedule.urls')),
]