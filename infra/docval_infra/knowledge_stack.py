# SPDX-License-Identifier: Apache-2.0
"""KnowledgeStack: Bedrock Knowledge Base over the samples (vector store: S3 Vectors).

- Data source: the `samples/` prefix of the samples bucket. Each sample has a `.metadata.json`
  with `documentType` and `kind`, so the agent filters the retrieval by type.
- Ingestion is started by the admin Lambda after a commit (the KB is not synced on a schedule).
"""

from __future__ import annotations

from aws_cdk import CfnOutput, Stack
from aws_cdk import aws_bedrock as bedrock
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3vectors as s3vectors
from constructs import Construct

from docval_infra.config import EnvConfig
from docval_infra.lambdas import acknowledge_wildcards
from docval_infra.storage_stack import SAMPLES_PREFIX


class KnowledgeStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: EnvConfig,
        samples: s3.IBucket,
        key: kms.IKey,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        c = config
        samples_arn = f"arn:aws:s3:::{c.samples_bucket}"  # literal: stable cdk-nag id
        vector_bucket = s3vectors.CfnVectorBucket(
            self,
            "Vectors",
            vector_bucket_name=c.resource_name(f"kb-{c.account}"),
            encryption_configuration=s3vectors.CfnVectorBucket.EncryptionConfigurationProperty(
                sse_type="AES256"
            ),
        )
        index = s3vectors.CfnIndex(
            self,
            "Index",
            index_name="samples",
            vector_bucket_arn=vector_bucket.attr_vector_bucket_arn,
            data_type="float32",
            dimension=c.bedrock.embedding_dimensions,
            distance_metric="cosine",
            # Bedrock stores the chunk text and its own metadata here; documentType stays filterable
            metadata_configuration=s3vectors.CfnIndex.MetadataConfigurationProperty(
                non_filterable_metadata_keys=["AMAZON_BEDROCK_TEXT", "AMAZON_BEDROCK_METADATA"]
            ),
        )
        embedding_arn = (
            f"arn:aws:bedrock:{self.region}::foundation-model/{c.bedrock.embedding_model}"
        )
        role = iam.Role(
            self,
            "KnowledgeBaseRole",
            assumed_by=iam.ServicePrincipal(
                "bedrock.amazonaws.com",
                conditions={"StringEquals": {"aws:SourceAccount": self.account}},
            ),
            description=f"{c.prefix}: Bedrock KB reads the samples and writes the vectors",
        )
        for st in (
            iam.PolicyStatement(
                sid="Embeddings", actions=["bedrock:InvokeModel"], resources=[embedding_arn]
            ),
            iam.PolicyStatement(
                sid="ListSamples",
                actions=["s3:ListBucket"],
                resources=[samples_arn],
                conditions={"StringLike": {"s3:prefix": [f"{SAMPLES_PREFIX}*"]}},
            ),
            iam.PolicyStatement(
                sid="ReadSamples",
                actions=["s3:GetObject"],
                resources=[f"{samples_arn}/{SAMPLES_PREFIX}*"],
            ),
            iam.PolicyStatement(sid="DataKey", actions=["kms:Decrypt"], resources=[key.key_arn]),
            iam.PolicyStatement(
                sid="Vectors",
                actions=[
                    "s3vectors:GetIndex",
                    "s3vectors:PutVectors",
                    "s3vectors:GetVectors",
                    "s3vectors:DeleteVectors",
                    "s3vectors:QueryVectors",
                    "s3vectors:ListVectors",
                ],
                resources=[index.attr_index_arn],
            ),
        ):
            role.add_to_principal_policy(st)
        kb = bedrock.CfnKnowledgeBase(
            self,
            "KnowledgeBase",
            name=c.resource_name("samples-kb"),
            description="Descriptions and real samples of each document type",
            role_arn=role.role_arn,
            knowledge_base_configuration=bedrock.CfnKnowledgeBase.KnowledgeBaseConfigurationProperty(
                type="VECTOR",
                vector_knowledge_base_configuration=bedrock.CfnKnowledgeBase.VectorKnowledgeBaseConfigurationProperty(
                    embedding_model_arn=embedding_arn,
                    embedding_model_configuration=bedrock.CfnKnowledgeBase.EmbeddingModelConfigurationProperty(
                        bedrock_embedding_model_configuration=bedrock.CfnKnowledgeBase.BedrockEmbeddingModelConfigurationProperty(
                            dimensions=c.bedrock.embedding_dimensions, embedding_data_type="FLOAT32"
                        )
                    ),
                ),
            ),
            storage_configuration=bedrock.CfnKnowledgeBase.StorageConfigurationProperty(
                type="S3_VECTORS",
                s3_vectors_configuration=bedrock.CfnKnowledgeBase.S3VectorsConfigurationProperty(
                    index_arn=index.attr_index_arn
                ),
            ),
        )
        kb.node.add_dependency(role)
        acknowledge_wildcards(
            role, {f"{samples_arn}/{SAMPLES_PREFIX}*": "The KB reads every sample of every type."}
        )
        source = bedrock.CfnDataSource(
            self,
            "Samples",
            name="samples",
            knowledge_base_id=kb.attr_knowledge_base_id,
            data_deletion_policy="DELETE",  # a deleted sample disappears from the KB
            data_source_configuration=bedrock.CfnDataSource.DataSourceConfigurationProperty(
                type="S3",
                s3_configuration=bedrock.CfnDataSource.S3DataSourceConfigurationProperty(
                    bucket_arn=samples_arn, inclusion_prefixes=[SAMPLES_PREFIX]
                ),
            ),
        )
        self.knowledge_base_id = kb.attr_knowledge_base_id
        self.knowledge_base_arn = kb.attr_knowledge_base_arn
        self.data_source_id = source.attr_data_source_id
        CfnOutput(self, "KnowledgeBaseId", value=self.knowledge_base_id)
        CfnOutput(self, "DataSourceId", value=self.data_source_id)
