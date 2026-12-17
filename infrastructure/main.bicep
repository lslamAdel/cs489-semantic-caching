// ============================================================================
// CS489 Cloud Computing — Semantic Caching on Microsoft Azure
// Declarative Infrastructure as Code (Rubric C3 Bonus + B1-B7 Core Stack)
// ============================================================================

@description('Primary Azure region for compute, networking, storage, and monitoring.')
param location string = resourceGroup().location

@description('Short naming prefix for all deployed resources.')
@minLength(3)
@maxLength(12)
param projectPrefix string = 'semcache'

@description('Environment tag (dev, eval, prod).')
@allowed([
  'dev'
  'eval'
  'prod'
])
param environmentName string = 'eval'

@description('Admin username for Ubuntu 24.04 LTS VMSS instances.')
param adminUsername string = 'azureuser'

@description('SSH ED25519 or RSA public key for VMSS instances (password auth is disabled).')
@secure()
param sshPublicKey string

@description('Restricted admin CIDR allowed for SSH to the public admin subnet (NEVER use 0.0.0.0/0).')
param adminAllowedCidr string

@description('VM size SKU for VMSS instances. Standard_E2as_v5 (2 vCPU) lets 1->2 autoscale fit a 4-vCPU Azure for Students quota; B-series sizes were unavailable in swedencentral (Dec 2026).')
param vmSku string = 'Standard_E2as_v5'

@description('Initial and minimum number of VMSS instances spread across Availability Zones 1 and 2.')
@minValue(1)
@maxValue(4)
param vmssMinInstances int = 1

@description('Maximum number of VMSS instances during Azure Monitor Autoscale scale-out.')
@minValue(2)
@maxValue(6)
param vmssMaxInstances int = 2

@description('Availability Zones for VMSS and Public Load Balancer.')
param availabilityZones array = [
  '1'
  '2'
]

@description('Availability Zones for the VM Scale Set only (defaults to availabilityZones). Override when a VM size has no capacity in a zone; [] = regional (non-zonal) VMSS. Public IPs keep availabilityZones because their zones cannot be changed after creation.')
param vmssZones array = availabilityZones

@description('Average VMSS CPU % over 3 minutes above which autoscale adds one instance.')
@minValue(5)
@maxValue(95)
param scaleOutCpuThreshold int = 60

@description('Average VMSS CPU % over 5 minutes below which autoscale removes one instance (must be below scaleOutCpuThreshold).')
@minValue(1)
@maxValue(90)
param scaleInCpuThreshold int = 25

@description('Default semantic similarity threshold tau served by the API (string, as Bicep has no floats). 0.66 came from the first calibration; set it to the QQP tau* (experiments/results/calibration_report.json) on redeploy.')
param similarityThreshold string = '0.66'

@description('Deploy Azure NAT Gateway for deterministic private-subnet outbound SNAT (~$0.045/hr while active).')
param enableNatGateway bool = true

@description('Deploy Azure Managed Redis Balanced B0 (RediSearch HNSW vector cache, ~$0.018/hr non-HA).')
param deployManagedRedis bool = true

@description('Deploy Azure OpenAI resource & model deployments inside this stack.')
param deployAzureOpenAi bool = true

@description('Region for Azure OpenAI (must be an allowed region with OpenAI quota on your subscription).')
param openAiLocation string = location

@description('Azure OpenAI chat model name (gpt-4.1-mini was used for the measured results; gpt-5-mini etc. also supported).')
param chatModelName string = 'gpt-4.1-mini'

@description('Azure OpenAI chat model version (2025-04-14 for gpt-4.1-mini; 2025-08-07 for gpt-5-mini).')
param chatModelVersion string = '2025-04-14'

@description('Azure OpenAI SKU for chat deployment (GlobalStandard or DataZoneStandard).')
param chatModelSku string = 'GlobalStandard'

@description('Provisioned TPM capacity (in thousands) for chat deployment — 20 (20K TPM) leaves headroom for the load test within the student quota.')
@minValue(1)
@maxValue(200)
param chatModelCapacityTpm int = 20

@description('Azure OpenAI version for text-embedding-3-small.')
param embeddingModelVersion string = '1'

@description('Azure OpenAI SKU for embedding deployment (GlobalStandard, DataZoneStandard, or Standard).')
param embeddingModelSku string = 'GlobalStandard'

@description('Provisioned TPM capacity (in thousands) for text-embedding-3-small — 20 (20K TPM) leaves headroom for the load test.')
@minValue(1)
@maxValue(200)
param embeddingModelCapacityTpm int = 20

@description('If deployAzureOpenAi=false, provide your existing Azure OpenAI endpoint URL.')
param existingOpenAiEndpoint string = ''

@description('Public Git repository URL cloned by cloud-init onto VMSS instances.')
param repoGitUrl string = ''

@description('Alert notification email for Azure Monitor Action Group.')
param alertEmail string = 'student@university.edu'

var uniqueSuffix = substring(uniqueString(resourceGroup().id, projectPrefix), 0, 6)
var baseName = '${projectPrefix}-${environmentName}-${uniqueSuffix}'
var storageAccountName = toLower(replace('st${projectPrefix}${uniqueSuffix}', '-', ''))

var commonTags = {
  Project: 'CS489-Semantic-Caching-LLM'
  Environment: environmentName
  ManagedBy: 'Azure-Bicep'
}

// ----------------------------------------------------------------------------
// 1. Identity & Access Management (Rubric B4: Managed Identity, Zero Keys)
// ----------------------------------------------------------------------------
resource appIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-${baseName}'
  location: location
  tags: commonTags
}

// ----------------------------------------------------------------------------
// 2. Monitoring: Log Analytics, App Insights & Action Group (Rubric B7)
// ----------------------------------------------------------------------------
resource logWorkspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'law-${baseName}'
  location: location
  tags: commonTags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: 30
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: 'appi-${baseName}'
  location: location
  kind: 'web'
  tags: commonTags
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logWorkspace.id
  }
}

resource actionGroup 'Microsoft.Insights/actionGroups@2023-01-01' = {
  name: 'ag-${baseName}'
  location: 'global'
  tags: commonTags
  properties: {
    groupShortName: 'cs489ag'
    enabled: true
    emailReceivers: [
      {
        name: 'TeamEmailAlert'
        emailAddress: alertEmail
        useCommonAlertSchema: true
      }
    ]
  }
}

// ----------------------------------------------------------------------------
// 3. Storage: Azure Blob Storage with Public Access Blocked & Versioning (B3)
// ----------------------------------------------------------------------------
resource storageAccount 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageAccountName
  location: location
  tags: commonTags
  sku: {
    name: 'Standard_LRS'
  }
  kind: 'StorageV2'
  properties: {
    accessTier: 'Hot'
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }
}

resource blobServices 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storageAccount
  name: 'default'
  properties: {
    isVersioningEnabled: true
    deleteRetentionPolicy: {
      enabled: true
      days: 7
    }
  }
}

resource rawContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobServices
  name: 'raw'
  properties: {
    publicAccess: 'None'
  }
}

resource processedContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobServices
  name: 'processed'
  properties: {
    publicAccess: 'None'
  }
}

resource resultsContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobServices
  name: 'results'
  properties: {
    publicAccess: 'None'
  }
}

// Least-Privilege RBAC: Storage Blob Data Contributor (ba92f5b4-2d11-453d-a403-e96b0029c9fe)
var storageBlobDataContributorRoleId = subscriptionResourceId(
  'Microsoft.Authorization/roleDefinitions',
  'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
)

resource storageRoleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storageAccount.id, appIdentity.id, storageBlobDataContributorRoleId)
  scope: storageAccount
  properties: {
    roleDefinitionId: storageBlobDataContributorRoleId
    principalId: appIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// Least-Privilege RBAC: Monitoring Metrics Publisher (3913510d-42f4-4e42-8a64-420c390055eb)
var monitoringMetricsPublisherRoleId = subscriptionResourceId(
  'Microsoft.Authorization/roleDefinitions',
  '3913510d-42f4-4e42-8a64-420c390055eb'
)

resource appInsightsRoleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appInsights.id, appIdentity.id, monitoringMetricsPublisherRoleId)
  scope: appInsights
  properties: {
    roleDefinitionId: monitoringMetricsPublisherRoleId
    principalId: appIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// ----------------------------------------------------------------------------
// 4. Azure OpenAI (Microsoft Foundry Models) + Passwordless RBAC
// ----------------------------------------------------------------------------
resource openAiAccount 'Microsoft.CognitiveServices/accounts@2024-10-01' = if (deployAzureOpenAi) {
  name: 'aoai-${baseName}'
  location: openAiLocation
  tags: commonTags
  kind: 'OpenAI'
  sku: {
    name: 'S0'
  }
  properties: {
    customSubDomainName: 'aoai-${baseName}'
    publicNetworkAccess: 'Enabled'
    disableLocalAuth: true
  }
}

resource chatDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = if (deployAzureOpenAi) {
  parent: openAiAccount
  name: chatModelName
  sku: {
    name: chatModelSku
    capacity: chatModelCapacityTpm
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: chatModelName
      version: chatModelVersion
    }
  }
}

resource embeddingDeployment 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = if (deployAzureOpenAi) {
  parent: openAiAccount
  name: 'text-embedding-3-small'
  dependsOn: [
    chatDeployment
  ]
  sku: {
    name: embeddingModelSku
    capacity: embeddingModelCapacityTpm
  }
  properties: {
    model: {
      format: 'OpenAI'
      name: 'text-embedding-3-small'
      version: embeddingModelVersion
    }
  }
}

// Least-Privilege RBAC: Cognitive Services OpenAI User (5e0bd9bd-7b93-4f28-af87-19fc36ad61bd)
var openAiUserRoleId = subscriptionResourceId(
  'Microsoft.Authorization/roleDefinitions',
  '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
)

resource openAiRoleAssignment 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (deployAzureOpenAi) {
  name: guid(resourceGroup().id, appIdentity.id, openAiUserRoleId, 'aoai')
  scope: openAiAccount
  properties: {
    roleDefinitionId: openAiUserRoleId
    principalId: appIdentity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

// ----------------------------------------------------------------------------
// 5. Semantic Cache: Azure Managed Redis Balanced B0 (RediSearch Vector Index)
// ----------------------------------------------------------------------------
resource managedRedis 'Microsoft.Cache/redisEnterprise@2025-07-01' = if (deployManagedRedis) {
  name: 'redis-${baseName}'
  location: location
  tags: commonTags
  sku: {
    name: 'Balanced_B0'
  }
  properties: {
    minimumTlsVersion: '1.2'
    highAvailability: 'Disabled'
    publicNetworkAccess: 'Enabled'
  }
}

resource managedRedisDb 'Microsoft.Cache/redisEnterprise/databases@2025-07-01' = if (deployManagedRedis) {
  parent: managedRedis
  name: 'default'
  properties: {
    clientProtocol: 'Encrypted'
    port: 10000
    clusteringPolicy: 'EnterpriseCluster'
    // Azure Managed Redis requires NoEviction when RediSearch vector indexing is enabled; key TTL via EXPIRE still runs.
    evictionPolicy: 'NoEviction'
    accessKeysAuthentication: 'Disabled'
    modules: [
      {
        name: 'RediSearch'
      }
    ]
  }
}

resource redisEntraAccessPolicy 'Microsoft.Cache/redisEnterprise/databases/accessPolicyAssignments@2025-07-01' = if (deployManagedRedis) {
  parent: managedRedisDb
  name: guid(resourceGroup().id, appIdentity.id, 'redis-default-policy')
  properties: {
    accessPolicyName: 'default'
    user: {
      objectId: appIdentity.properties.principalId
    }
  }
}

// ----------------------------------------------------------------------------
// 6. Networking: Custom VNet, Public/Private Subnets, NSGs & NAT Gateway (B5)
// ----------------------------------------------------------------------------
resource nsgAdmin 'Microsoft.Network/networkSecurityGroups@2023-11-01' = {
  name: 'nsg-admin-${baseName}'
  location: location
  tags: commonTags
  properties: {
    securityRules: [
      {
        name: 'Allow-SSH-From-Restricted-Admin-CIDR-Only'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '22'
          sourceAddressPrefix: adminAllowedCidr
          destinationAddressPrefix: '*'
        }
      }
      {
        name: 'Deny-All-Other-Inbound-SSH'
        properties: {
          priority: 200
          direction: 'Inbound'
          access: 'Deny'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '22'
          sourceAddressPrefix: '*'
          destinationAddressPrefix: '*'
        }
      }
    ]
  }
}

resource nsgApp 'Microsoft.Network/networkSecurityGroups@2023-11-01' = {
  name: 'nsg-app-${baseName}'
  location: location
  tags: commonTags
  properties: {
    securityRules: [
      {
        name: 'Allow-LoadBalancer-HealthProbe'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '8000'
          sourceAddressPrefix: 'AzureLoadBalancer'
          destinationAddressPrefix: '*'
        }
      }
      {
        name: 'Allow-HTTP-8000-Inbound-Via-LB'
        properties: {
          priority: 110
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '8000'
          sourceAddressPrefix: 'Internet'
          destinationAddressPrefix: '10.48.2.0/24'
        }
      }
      {
        name: 'Allow-Internal-SSH-From-Admin-Subnet-Only'
        properties: {
          priority: 120
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '22'
          sourceAddressPrefix: '10.48.1.0/24'
          destinationAddressPrefix: '10.48.2.0/24'
        }
      }
      {
        name: 'Deny-Direct-Internet-Inbound-Other-Ports'
        properties: {
          priority: 400
          direction: 'Inbound'
          access: 'Deny'
          protocol: '*'
          sourcePortRange: '*'
          destinationPortRange: '*'
          sourceAddressPrefix: 'Internet'
          destinationAddressPrefix: '*'
        }
      }
    ]
  }
}

resource natPublicIp 'Microsoft.Network/publicIPAddresses@2023-11-01' = if (enableNatGateway) {
  name: 'pip-nat-${baseName}'
  location: location
  tags: commonTags
  sku: {
    name: 'Standard'
  }
  zones: empty(availabilityZones) ? null : availabilityZones
  properties: {
    publicIPAllocationMethod: 'Static'
  }
}

resource natGateway 'Microsoft.Network/natGateways@2023-11-01' = if (enableNatGateway) {
  name: 'nat-${baseName}'
  location: location
  tags: commonTags
  sku: {
    name: 'Standard'
  }
  properties: {
    idleTimeoutInMinutes: 4
    publicIpAddresses: [
      {
        id: natPublicIp!.id
      }
    ]
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2023-11-01' = {
  name: 'vnet-${baseName}'
  location: location
  tags: commonTags
  properties: {
    addressSpace: {
      addressPrefixes: [
        '10.48.0.0/16'
      ]
    }
    subnets: [
      {
        name: 'snet-public-admin'
        properties: {
          addressPrefix: '10.48.1.0/24'
          networkSecurityGroup: {
            id: nsgAdmin.id
          }
        }
      }
      {
        name: 'snet-private-app'
        properties: {
          addressPrefix: '10.48.2.0/24'
          defaultOutboundAccess: false
          networkSecurityGroup: {
            id: nsgApp.id
          }
          natGateway: enableNatGateway ? {
            id: natGateway!.id
          } : null
          serviceEndpoints: [
            {
              service: 'Microsoft.Storage'
            }
            {
              service: 'Microsoft.CognitiveServices'
            }
          ]
        }
      }
      {
        name: 'snet-private-data'
        properties: {
          addressPrefix: '10.48.3.0/24'
          defaultOutboundAccess: false
        }
      }
    ]
  }
}

// ----------------------------------------------------------------------------
// 7. Standard Public Load Balancer & Zonal VM Scale Set (Rubric B2 & B6)
// ----------------------------------------------------------------------------
resource lbPublicIp 'Microsoft.Network/publicIPAddresses@2023-11-01' = {
  name: 'pip-lb-${baseName}'
  location: location
  tags: commonTags
  sku: {
    name: 'Standard'
  }
  zones: empty(availabilityZones) ? null : availabilityZones
  properties: {
    publicIPAllocationMethod: 'Static'
  }
}

resource loadBalancer 'Microsoft.Network/loadBalancers@2023-11-01' = {
  name: 'lb-${baseName}'
  location: location
  tags: commonTags
  sku: {
    name: 'Standard'
  }
  properties: {
    frontendIPConfigurations: [
      {
        name: 'LoadBalancerFrontEnd'
        properties: {
          publicIPAddress: {
            id: lbPublicIp.id
          }
        }
      }
    ]
    backendAddressPools: [
      {
        name: 'SemCacheBackendPool'
      }
    ]
    probes: [
      {
        name: 'FastApiHealthProbe'
        properties: {
          protocol: 'Http'
          port: 8000
          requestPath: '/health'
          intervalInSeconds: 15
          numberOfProbes: 2
        }
      }
    ]
    loadBalancingRules: [
      {
        name: 'Http80ToFastApi8000'
        properties: {
          frontendIPConfiguration: {
            id: resourceId('Microsoft.Network/loadBalancers/frontendIPConfigurations', 'lb-${baseName}', 'LoadBalancerFrontEnd')
          }
          backendAddressPool: {
            id: resourceId('Microsoft.Network/loadBalancers/backendAddressPools', 'lb-${baseName}', 'SemCacheBackendPool')
          }
          probe: {
            id: resourceId('Microsoft.Network/loadBalancers/probes', 'lb-${baseName}', 'FastApiHealthProbe')
          }
          protocol: 'Tcp'
          frontendPort: 80
          backendPort: 8000
          idleTimeoutInMinutes: 4
          enableTcpReset: true
        }
      }
    ]
  }
}

var effectiveOpenAiEndpoint = deployAzureOpenAi ? openAiAccount!.properties.endpoint : existingOpenAiEndpoint
var effectiveRedisHost = deployManagedRedis ? managedRedis!.properties.hostName : ''
var effectiveCacheBackend = deployManagedRedis ? 'redis' : 'memory'
var effectiveRedisAuthMode = deployManagedRedis ? 'entra' : 'none'

var cloudInitRendered = replace(
  replace(
    replace(
      replace(
        replace(
          replace(
            replace(
              replace(
                replace(
                  replace(
                    replace(
                      loadTextContent('cloud-init.yaml'),
                      '__MANAGED_IDENTITY_CLIENT_ID__',
                      appIdentity.properties.clientId
                    ),
                    '__MANAGED_IDENTITY_PRINCIPAL_ID__',
                    appIdentity.properties.principalId
                  ),
                  '__AZURE_OPENAI_ENDPOINT__',
                  effectiveOpenAiEndpoint
                ),
                '__AZURE_OPENAI_CHAT_DEPLOYMENT__',
                chatModelName
              ),
              '__AZURE_OPENAI_EMBEDDING_DEPLOYMENT__',
              'text-embedding-3-small'
            ),
            '__CACHE_BACKEND__',
            effectiveCacheBackend
          ),
          '__REDIS_AUTH_MODE__',
          effectiveRedisAuthMode
        ),
        '__AZURE_REDIS_HOST__',
        effectiveRedisHost
      ),
      '__AZURE_REDIS_PORT__',
      '10000'
    ),
    '__AZURE_STORAGE_ACCOUNT_URL__',
    storageAccount.properties.primaryEndpoints.blob
  ),
  '__APPINSIGHTS_CONNECTION_STRING__',
  appInsights.properties.ConnectionString
)
var cloudInitFinal = replace(replace(cloudInitRendered, '__REPO_GIT_URL__', repoGitUrl), '__SIMILARITY_THRESHOLD__', similarityThreshold)

resource vmss 'Microsoft.Compute/virtualMachineScaleSets@2024-03-01' = {
  name: 'vmss-${baseName}'
  location: location
  tags: commonTags
  zones: empty(vmssZones) ? null : vmssZones
  sku: {
    name: vmSku
    tier: 'Standard'
    capacity: vmssMinInstances
  }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${appIdentity.id}': {}
    }
  }
  properties: {
    orchestrationMode: 'Uniform'
    upgradePolicy: {
      mode: 'Manual'
    }
    overprovision: false
    zoneBalance: length(vmssZones) > 1
    virtualMachineProfile: {
      osProfile: {
        computerNamePrefix: 'semvm'
        adminUsername: adminUsername
        customData: base64(cloudInitFinal)
        linuxConfiguration: {
          disablePasswordAuthentication: true
          ssh: {
            publicKeys: [
              {
                path: '/home/${adminUsername}/.ssh/authorized_keys'
                keyData: sshPublicKey
              }
            ]
          }
        }
      }
      storageProfile: {
        imageReference: {
          publisher: 'Canonical'
          offer: 'ubuntu-24_04-lts'
          sku: 'server'
          version: 'latest'
        }
        osDisk: {
          createOption: 'FromImage'
          caching: 'ReadWrite'
          diskSizeGB: 32
          managedDisk: {
            storageAccountType: 'StandardSSD_LRS'
          }
        }
      }
      networkProfile: {
        networkInterfaceConfigurations: [
          {
            name: 'nic-semcache'
            properties: {
              primary: true
              ipConfigurations: [
                {
                  name: 'ipconfig1'
                  properties: {
                    subnet: {
                      id: '${vnet.id}/subnets/snet-private-app'
                    }
                    loadBalancerBackendAddressPools: [
                      {
                        id: '${loadBalancer.id}/backendAddressPools/SemCacheBackendPool'
                      }
                    ]
                  }
                }
              ]
            }
          }
        ]
      }
    }
  }
}

// Azure Monitor Autoscale Rules across Availability Zones 1 & 2 (Rubric B6)
resource vmssAutoscale 'Microsoft.Insights/autoscalesettings@2022-10-01' = {
  name: 'autoscale-${baseName}'
  location: location
  tags: commonTags
  properties: {
    enabled: true
    targetResourceUri: vmss.id
    profiles: [
      {
        name: 'CpuDrivenAutoscaleProfile'
        capacity: {
          minimum: string(vmssMinInstances)
          maximum: string(vmssMaxInstances)
          default: string(vmssMinInstances)
        }
        rules: [
          {
            metricTrigger: {
              metricName: 'Percentage CPU'
              metricResourceUri: vmss.id
              timeGrain: 'PT1M'
              statistic: 'Average'
              timeWindow: 'PT3M'
              timeAggregation: 'Average'
              operator: 'GreaterThan'
              threshold: scaleOutCpuThreshold
            }
            scaleAction: {
              direction: 'Increase'
              type: 'ChangeCount'
              value: '1'
              cooldown: 'PT3M'
            }
          }
          {
            metricTrigger: {
              metricName: 'Percentage CPU'
              metricResourceUri: vmss.id
              timeGrain: 'PT1M'
              statistic: 'Average'
              timeWindow: 'PT5M'
              timeAggregation: 'Average'
              operator: 'LessThan'
              threshold: scaleInCpuThreshold
            }
            scaleAction: {
              direction: 'Decrease'
              type: 'ChangeCount'
              value: '1'
              cooldown: 'PT5M'
            }
          }
        ]
      }
    ]
  }
}

// ----------------------------------------------------------------------------
// 8. Azure Monitor Metric Alert Rules (Rubric B7: >= 1 Alarm)
// ----------------------------------------------------------------------------
resource highCpuAlert 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: 'alert-high-cpu-${baseName}'
  location: 'global'
  tags: commonTags
  properties: {
    description: 'Fires when VMSS average CPU exceeds 75% for 5 minutes.'
    severity: 2
    enabled: true
    scopes: [
      vmss.id
    ]
    evaluationFrequency: 'PT1M'
    windowSize: 'PT5M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          name: 'HighCpuCondition'
          metricName: 'Percentage CPU'
          operator: 'GreaterThan'
          threshold: 75
          timeAggregation: 'Average'
          criterionType: 'StaticThresholdCriterion'
        }
      ]
    }
    actions: [
      {
        actionGroupId: actionGroup.id
      }
    ]
  }
}

resource lbHealthAlert 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: 'alert-lb-health-${baseName}'
  location: 'global'
  tags: commonTags
  properties: {
    description: 'Fires when Load Balancer DIP availability drops below 50%.'
    severity: 1
    enabled: true
    scopes: [
      loadBalancer.id
    ]
    evaluationFrequency: 'PT1M'
    windowSize: 'PT5M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          name: 'UnhealthyBackendCondition'
          metricName: 'DipAvailability'
          operator: 'LessThan'
          threshold: 50
          timeAggregation: 'Average'
          criterionType: 'StaticThresholdCriterion'
        }
      ]
    }
    actions: [
      {
        actionGroupId: actionGroup.id
      }
    ]
  }
}

// ----------------------------------------------------------------------------
// Outputs for deployment scripts & verification evidence
// ----------------------------------------------------------------------------
output loadBalancerPublicIp string = lbPublicIp.properties.ipAddress
output serviceEndpointUrl string = 'http://${lbPublicIp.properties.ipAddress}'
output storageAccountName string = storageAccount.name
output storageBlobEndpoint string = storageAccount.properties.primaryEndpoints.blob
output managedIdentityClientId string = appIdentity.properties.clientId
output managedIdentityPrincipalId string = appIdentity.properties.principalId
output vmssName string = vmss.name
output openAiEndpoint string = effectiveOpenAiEndpoint
output redisHostName string = effectiveRedisHost
output logAnalyticsWorkspaceId string = logWorkspace.id
