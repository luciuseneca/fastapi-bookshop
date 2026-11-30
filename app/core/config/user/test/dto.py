from dataclasses import dataclass

from app.user.db.postgres.models import OAuthProviderENUM, UserStatusENUM

@dataclass(frozen=True, slots=True)
class CustomerTestConf:
    email: str = "test@example.com"
    username: str = "Test"
    password: str = "Hashedpassword12345&"
    status: UserStatusENUM = UserStatusENUM.ACTIVE

user_test_conf = CustomerTestConf()


@dataclass(frozen=True, slots=True)
class CustomerGoogleTestConf:
    email: str = "testgoogle@example.com"
    username: str = "Test Google"
    password: str | None = None
    oauth_provider: OAuthProviderENUM = OAuthProviderENUM.GOOGLE
    oauth_id: str = "google-test-oauth-id-123"
    status: UserStatusENUM = UserStatusENUM.ACTIVE

user_google_test_conf = CustomerGoogleTestConf()


@dataclass(frozen=True, slots=True)
class CustomerGithubTestConf:
    email: str = "testgithub@example.com"
    username: str = "Test Github"
    password: str | None = None
    oauth_provider: OAuthProviderENUM = OAuthProviderENUM.GITHUB
    oauth_id: str = "github-test-oauth-id-123"
    status: UserStatusENUM = UserStatusENUM.ACTIVE

user_github_test_conf = CustomerGithubTestConf()