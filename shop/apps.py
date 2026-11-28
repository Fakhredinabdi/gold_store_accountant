from django.apps import AppConfig


class ShopConfig(AppConfig):
    name = "shop"

    def ready(self):
        from pillow_heif import register_heif_opener

        register_heif_opener()
