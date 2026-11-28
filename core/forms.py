from django import forms
from django.core.exceptions import ValidationError

from .models import MenuItem, Order

ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_IMAGE_BYTES = 2 * 1024 * 1024  # 2 MB


class MenuItemForm(forms.ModelForm):
    class Meta:
        model = MenuItem
        fields = ["name", "category", "price", "available", "image"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Item name"}),
            "category": forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Meals, Snacks, Drinks"}),
            "price": forms.NumberInput(attrs={"class": "form-control", "step": "0.01", "min": "0"}),
            "available": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "image": forms.ClearableFileInput(attrs={"class": "form-control", "accept": "image/jpeg,image/png,image/webp"}),
        }

    def clean_image(self):
        image = self.cleaned_data.get("image")
        # image may be False (clear) or an UploadedFile or None
        if image and hasattr(image, "content_type"):
            if image.content_type not in ALLOWED_IMAGE_TYPES:
                raise ValidationError(
                    f"File type '{image.content_type}' is not allowed. "
                    "Please upload a JPG, PNG, or WebP image."
                )
            if image.size > MAX_IMAGE_BYTES:
                raise ValidationError(
                    f"Image is {image.size // 1024} KB — maximum allowed is 2 048 KB (2 MB)."
                )
        return image


class HistoryFilterForm(forms.Form):
    date_from = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
        label="From",
    )
    date_to = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date", "class": "form-control"}),
        label="To",
    )
    status = forms.ChoiceField(
        required=False,
        choices=[("", "All statuses")] + Order.STATUS_CHOICES,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="Status",
    )
    order_number = forms.CharField(
        required=False,
        max_length=10,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. A0001"}),
        label="Order #",
    )


class CardForm(forms.Form):
    card_uid = forms.CharField(
        max_length=32,
        label="Card ID",
        widget=forms.TextInput(attrs={
            "class": "kiosk-input",
            "placeholder": "Scan or type your card ID",
            "autofocus": True,
            "autocomplete": "off",
            "spellcheck": "false",
        }),
    )


class PinForm(forms.Form):
    pin = forms.CharField(
        max_length=10,
        label="PIN",
        widget=forms.PasswordInput(attrs={
            "class": "kiosk-pin-input",
            "placeholder": "• • • •",
            "autofocus": True,
            "autocomplete": "off",
            "inputmode": "numeric",
            "pattern": "[0-9]*",
        }),
    )


class MeLoginForm(forms.Form):
    card_uid = forms.CharField(
        max_length=32,
        label="Card ID",
        widget=forms.TextInput(attrs={
            "class": "form-control form-control-lg",
            "placeholder": "Enter your card ID",
            "autofocus": True,
            "autocomplete": "off",
        }),
    )
    pin = forms.CharField(
        max_length=10,
        label="PIN",
        widget=forms.PasswordInput(attrs={
            "class": "form-control form-control-lg",
            "placeholder": "••••",
            "autocomplete": "off",
            "inputmode": "numeric",
        }),
    )
