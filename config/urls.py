from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

class RoleAwareLoginView(auth_views.LoginView):
    template_name = "staff/login.html"

    def get_default_redirect_url(self):
        user = self.request.user
        if (
            user.is_authenticated
            and not user.is_superuser
            and user.groups.filter(name="University Admin").exists()
            and not user.groups.filter(name="Catering").exists()
        ):
            return "/university/"
        return super().get_default_redirect_url()


urlpatterns = [
    path("admin/", admin.site.urls),

    # Staff & University Console authentication
    path("accounts/login/", RoleAwareLoginView.as_view(), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),

    # Kiosk (public)
    path("", include("core.urls_kiosk", namespace="kiosk")),

    # Staff dashboard (Catering / legacy staff)
    path("staff/", include("core.urls_staff", namespace="staff")),

    # University Console (University Admin)
    path("university/", include("core.urls_university", namespace="university")),

    # Student balance (self-service, no Django auth)
    path("me/", include("core.urls_me", namespace="me")),
]

# Serve media files in development
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
