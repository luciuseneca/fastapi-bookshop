from datetime import datetime
from fastapi import Request
from sqladmin import ModelView
from sqladmin.filters import OperationColumnFilter
from app.admin.user.filters import OauthProviderFilterAdmin, UserRoleFilterAdmin, UserStatusFilterAdmin
from app.admin.column_type_formatters import datetime_format
from app.user.db.postgres.models import UserModel, UserStatusENUM

class UserAdmin(ModelView, model=UserModel):
    """Manage user accounts in the admin interface.

    Configure the displayed fields, role filters, and editable account
    attributes for the user model.
    """

    name = "User"
    name_plural = "Users"
    icon = "fa-solid fa-user"
    identity = "user"
    can_delete = False
    admin_ignored_fields = {"interests_onboarding_pending"}

    column_labels = {
        UserModel.status: "status",
        UserModel.role: "role",
        UserModel.created_at: "created at",
        UserModel.updated_at: "updated at"
    }
    column_type_formatters = {
        datetime: datetime_format
    }

    # list
    column_list = [
        UserModel.id,
        UserModel.email,
        UserModel.username,
        UserModel.oauth_provider,
        UserModel.status,
        UserModel.role,
        UserModel.created_at,
        UserModel.updated_at,
    ]
    column_formatters = {
        UserModel.username: lambda m, a: m.username[:10] if m.username else ""
    }
    column_searchable_list = [UserModel.id, UserModel.email]
    column_sortable_list = [UserModel.id, UserModel.created_at]
    column_filters = [
        OauthProviderFilterAdmin(),
        UserRoleFilterAdmin(),
        UserStatusFilterAdmin(),
        OperationColumnFilter(UserModel.email),
    ]
    
    page_size = 25
    page_size_options = [25, 50, 100, 200]

    # detail
    column_details_list = [
        UserModel.id,
        UserModel.email,
        UserModel.username,
        UserModel.status,
        UserModel.role,
        UserModel.oauth_provider,
        UserModel.oauth_id,
        UserModel.created_at,
        UserModel.updated_at,
    ]

    # form
    form_columns = [
        UserModel.email,
        UserModel.username,
        UserModel.password,
        UserModel.role,
        UserModel.status,
        UserModel.reviews
    ]
    form_args = {
        "status": {
            "coerce": str,
            "default": UserStatusENUM.ACTIVE.value,
            "description": "Existing accounts can only be disabled here.",
        },
    }
    form_ajax_refs = {
        "reviews": {
            "fields": ("id",),
            "order_by": "id",
        }
    }

    form_create_rules = [
        "email",
        "username",
        "password",
        "role",
        "status",
    ]
    form_edit_rules = [
        "username",
        "role",
        "status",
    ]

    async def on_model_change(
        self, data: dict, model: UserModel, is_created: bool, request: Request,
    ) -> None:
        if "status" not in data:
            return

        status = UserStatusENUM(data["status"])
        if is_created:
            if status == UserStatusENUM.PENDING_VERIFICATION:
                raise ValueError("Pending accounts must start with email registration.")
        elif status == model.status:
            # Avoid writing a status from the form when only other fields changed.
            data.pop("status")
        elif status != UserStatusENUM.DISABLED:
            raise ValueError("Existing accounts can only be disabled here.")
