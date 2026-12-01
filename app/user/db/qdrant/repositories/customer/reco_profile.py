from dataclasses import dataclass

from qdrant_client import AsyncQdrantClient
from qdrant_client.models import FieldCondition, Filter, HasIdCondition, MatchValue
from app.core.config.user.customer.personal_book_reco import RECO_PROFILE_VERSION
from app.shared.db.qdrant.base_repository import BaseQdrantREPO

CUSTOMER_RECO_PROFILE_COLLECTION = "user_reco_profile"

@dataclass(slots=True)
class CustomerQdrantSimilarDTO:
    user_id: int
    score: float

    top_categories: list[int]
    top_authors: list[int]


class CustomerRecoProfileQdrantREPO(BaseQdrantREPO):
    def __init__(
        self,
        qdrant_client: AsyncQdrantClient,
    ):
        super().__init__(
            qdrant_client=qdrant_client,
            collection_name=CUSTOMER_RECO_PROFILE_COLLECTION,
        )

    async def find_similar_customers(
        self,
        vector: list[float],
        limit: int = 50,
        exclude_id: int | None = None,
    ) -> list[CustomerQdrantSimilarDTO]:
        query_filter = Filter(
            must=[
                FieldCondition(
                    key="profile_version",
                    match=MatchValue(value=RECO_PROFILE_VERSION),
                )
            ],
            must_not=[HasIdCondition(has_id=[exclude_id])] if exclude_id is not None else None,
        )

        results = await self.client.query_points(
            collection_name=self.collection_name,
            query=vector,
            query_filter=query_filter,
            limit=limit,
            with_payload=True,
        )

        return [
            CustomerQdrantSimilarDTO(
                user_id=int(point.id),
                score=float(point.score),
                top_categories=(
                    point.payload.get("top_categories", [])
                    if point.payload
                    else []
                ),
                top_authors=(
                    point.payload.get("top_authors", [])
                    if point.payload
                    else []
                ),
            )
            for point in results.points
        ]
