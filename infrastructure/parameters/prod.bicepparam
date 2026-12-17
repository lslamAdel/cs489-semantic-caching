using '../main.bicep'

// Replace placeholders via CLI overrides in scripts/deploy_azure.sh (never commit secrets)
param projectPrefix = 'semcache'
param environmentName = 'eval'
param vmSku = 'Standard_B2ats_v2'
param vmssMinInstances = 2
param vmssMaxInstances = 3
param enableNatGateway = true
param deployManagedRedis = true
param deployAzureOpenAi = true
param sshPublicKey = 'REPLACE_AT_DEPLOY_TIME_WITH_SSH_ED25519_PUBKEY'
param adminAllowedCidr = 'REPLACE_WITH_YOUR_PUBLIC_IPV4/32'
param repoGitUrl = 'https://github.com/YOUR_ORG/semantic-caching-project.git'
param alertEmail = 'shahd.246719@university.edu'
