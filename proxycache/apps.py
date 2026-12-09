from django.apps import AppConfig


class ProxycacheConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "proxycache"

    def ready(self):
        from proxycache.services import video_storage

        video_storage.log_video_storage_status()
