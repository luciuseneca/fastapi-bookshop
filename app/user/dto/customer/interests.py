from dataclasses import dataclass


@dataclass(slots=True)
class CustomerInterestCategoryDTO:
    id: int
    title: str


@dataclass(slots=True)
class CustomerInterestsDTO:
    category_ids: list[int]
    categories: list[CustomerInterestCategoryDTO]
    onboarding_pending: bool
