from app.user.db.postgres.models import OAuthProviderENUM, UserRoleENUM, UserStatusENUM

class UserRoleFilterAdmin:
    title = "User Role"
    parameter_name = "role"

    def lookups(self, request, model, run_query) -> list[tuple[str, str]]:
        return [
            (role.value, role.value.capitalize())
            for role in UserRoleENUM
        ]

    async def get_filtered_query(self, stmt, value, model):
        if value:
            stmt = stmt.where(model.role == value)

        return stmt
    

class OauthProviderFilterAdmin:
    title = "Oauth"
    parameter_name = "oauth"

    def lookups(self, request, model, run_query) -> list[tuple[str, str]]:
        return [
            (provider.value, provider.value.capitalize())
            for provider in OAuthProviderENUM
        ]

    async def get_filtered_query(self, stmt, value, model):
        if value:
            stmt = stmt.where(model.oauth_provider == value)

        return stmt


class UserStatusFilterAdmin:
    title = "User Status"
    parameter_name = "status"

    def lookups(self, request, model, run_query) -> list[tuple[str, str]]:
        return [
            (status.value, status.value.replace("_", " ").capitalize())
            for status in UserStatusENUM
        ]

    async def get_filtered_query(self, stmt, value, model):
        if value in UserStatusENUM:
            stmt = stmt.where(model.status == UserStatusENUM(value))

        return stmt
