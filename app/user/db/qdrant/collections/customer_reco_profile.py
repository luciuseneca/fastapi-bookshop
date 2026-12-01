from qdrant_client import AsyncQdrantClient
from qdrant_client.models import PayloadSchemaType
from app.user.db.qdrant.repositories.customer.reco_profile import CUSTOMER_RECO_PROFILE_COLLECTION
from app.core.config.shared.qdrant.embedding import VECTOR_SIZE
from app.shared.db.qdrant.collections.base import BaseQdrantCollection

class CustomerRecoProfileQdrantCollection(BaseQdrantCollection):
    def __init__(
        self,
        qdrant_client: AsyncQdrantClient,
    ):
        super().__init__(
            qdrant_client=qdrant_client,
            collection_name=CUSTOMER_RECO_PROFILE_COLLECTION,
        )

    @property
    def vector_size(self) -> int:
        return VECTOR_SIZE

    @property
    def payload_indexes(self) -> dict[str, PayloadSchemaType]:
        return {"profile_version": PayloadSchemaType.INTEGER}
