from aws_cdk import aws_iam as iam
from constructs import Construct

from src.config import EksConfig


class EksIamRoles(Construct):
    """IAM roles and fine-grained custom policy for EKS Auto Mode clusters.

    Creates:
    - cluster_role (eks-<name>-role)      – assumed by eks.amazonaws.com
    - node_role    (eks-<name>-node-role) – assumed by ec2.amazonaws.com for auto-provisioned nodes

    A custom managed policy (eks-<name>-policy) with fine-grained EKS permissions is
    attached to the cluster role in addition to the required AWS-managed policies.
    """

    cluster_role: iam.Role
    node_role: iam.Role

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        config: EksConfig,
    ) -> None:
        super().__init__(scope, construct_id)
        cluster_name = config.name

        # Fine-grained custom policy covering explicit EKS management operations.
        # Named per cluster so permissions are auditable and scoped to this cluster.
        management_policy = iam.ManagedPolicy(
            self,
            "ManagementPolicy",
            managed_policy_name=f"eks-{cluster_name}-policy",
            statements=[
                iam.PolicyStatement(
                    sid="EksClusterManagement",
                    effect=iam.Effect.ALLOW,
                    actions=[
                        # Cluster lifecycle
                        "eks:DescribeCluster",
                        "eks:ListClusters",
                        "eks:CreateCluster",
                        "eks:DeleteCluster",
                        "eks:UpdateClusterConfig",
                        "eks:UpdateClusterVersion",
                        "eks:TagResource",
                        "eks:UntagResource",
                        "eks:ListTagsForResource",
                        # Node group management
                        "eks:CreateNodegroup",
                        "eks:DeleteNodegroup",
                        "eks:DescribeNodegroup",
                        "eks:ListNodegroups",
                        "eks:UpdateNodegroupConfig",
                        "eks:UpdateNodegroupVersion",
                        # Access entries (IAM ↔ Kubernetes RBAC)
                        "eks:CreateAccessEntry",
                        "eks:DeleteAccessEntry",
                        "eks:DescribeAccessEntry",
                        "eks:ListAccessEntries",
                        "eks:AssociateAccessPolicy",
                        "eks:DisassociateAccessPolicy",
                        "eks:ListAssociatedAccessPolicies",
                        # Add-on management
                        "eks:CreateAddon",
                        "eks:DeleteAddon",
                        "eks:DescribeAddon",
                        "eks:ListAddons",
                        "eks:UpdateAddon",
                        "eks:DescribeAddonVersions",
                        # Identity provider configs
                        "eks:AssociateIdentityProviderConfig",
                        "eks:DisassociateIdentityProviderConfig",
                        "eks:DescribeIdentityProviderConfig",
                        "eks:ListIdentityProviderConfigs",
                    ],
                    resources=["*"],
                ),
                iam.PolicyStatement(
                    sid="EksControlPlaneLogging",
                    effect=iam.Effect.ALLOW,
                    actions=[
                        "logs:CreateLogGroup",
                        "logs:CreateLogStream",
                        "logs:PutLogEvents",
                        "logs:DescribeLogGroups",
                        "logs:DescribeLogStreams",
                    ],
                    resources=["arn:aws:logs:*:*:log-group:/aws/eks/*"],
                ),
            ],
        )

        self.cluster_role = iam.Role(
            self,
            "ClusterRole",
            role_name=f"eks-{cluster_name}-role",
            assumed_by=iam.ServicePrincipal("eks.amazonaws.com").with_session_tags(),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(p)
                for p in config.iam.cluster_role_policies
            ] + [management_policy],
        )

        # Auto Mode provisions nodes automatically; the cluster assigns this role
        # to every auto-provisioned node.  Minimal permissions per AWS guidance.
        self.node_role = iam.Role(
            self,
            "NodeRole",
            role_name=f"eks-{cluster_name}-node-role",
            assumed_by=iam.ServicePrincipal("ec2.amazonaws.com"),
            managed_policies=[
                iam.ManagedPolicy.from_aws_managed_policy_name(p)
                for p in config.iam.node_role_policies
            ],
        )
