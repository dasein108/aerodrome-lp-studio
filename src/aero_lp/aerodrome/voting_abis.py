"""
Aerodrome Voting ABIs — Voter, VotingEscrow, RewardsDistributor, Sugar contracts

Read-only ABIs for voting data fetching. Write ABIs will be added in Phase 3.
"""

# ─── Contract Addresses ────────────────────────────────────────────────────────

VOTING_CONTRACTS = {
    "voter": "0x16613524e02ad97eDfeF371bC883F2F5d6C480A5",
    "voting_escrow": "0xeBf418Fe2512e7E6bd9b87a8F0f294aCDC67e6B4",
    "rewards_distributor": "0x227f65131A261548b057215bB1D5Ab2997964C7d",
    "rewards_sugar": "0x1b121EfDaF4ABb8785a315C51D29BCE0552A7678",
    "ve_sugar": "0x4d6A741cEE6A8cC5632B2d948C050303F6246D24",
    "lp_sugar": "0x3058f92ebf83e2536f2084f20f7c0357d7d3ccfe",
    "relay_sugar": "0x3dd0849D66DBd63D06f11442502e200601c50790",
}

# ─── Voter ABI (read functions) ────────────────────────────────────────────────

VOTER_READ_ABI = [
    # Already in contracts.py: gauges, isGauge, length, pools
    {
        "name": "weights",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_pool", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "votes",
        "type": "function",
        "stateMutability": "view",
        "inputs": [
            {"name": "_tokenId", "type": "uint256"},
            {"name": "_pool", "type": "address"},
        ],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "poolVote",
        "type": "function",
        "stateMutability": "view",
        "inputs": [
            {"name": "_tokenId", "type": "uint256"},
            {"name": "_index", "type": "uint256"},
        ],
        "outputs": [{"name": "", "type": "address"}],
    },
    {
        "name": "totalWeight",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "gaugeToFees",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_gauge", "type": "address"}],
        "outputs": [{"name": "", "type": "address"}],
    },
    {
        "name": "gaugeToBribe",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_gauge", "type": "address"}],
        "outputs": [{"name": "", "type": "address"}],
    },
    {
        "name": "claimable",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_gauge", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "isAlive",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_gauge", "type": "address"}],
        "outputs": [{"name": "", "type": "bool"}],
    },
    {
        "name": "gauges",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_pool", "type": "address"}],
        "outputs": [{"name": "", "type": "address"}],
    },
    {
        "name": "lastVoted",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_tokenId", "type": "uint256"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "poolVoteLength",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_tokenId", "type": "uint256"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
]

# ─── VotingEscrow ABI (read functions) ─────────────────────────────────────────

VOTING_ESCROW_READ_ABI = [
    {
        "name": "locked",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_tokenId", "type": "uint256"}],
        "outputs": [
            {"name": "amount", "type": "int128"},
            {"name": "end", "type": "uint256"},
            {"name": "isPermanent", "type": "bool"},
        ],
    },
    {
        "name": "balanceOfNFT",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_tokenId", "type": "uint256"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "ownerOf",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_tokenId", "type": "uint256"}],
        "outputs": [{"name": "", "type": "address"}],
    },
    {
        "name": "balanceOf",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_owner", "type": "address"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "tokenOfOwnerByIndex",
        "type": "function",
        "stateMutability": "view",
        "inputs": [
            {"name": "_owner", "type": "address"},
            {"name": "_index", "type": "uint256"},
        ],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "totalSupply",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}],
    },
]

# ─── RewardsDistributor ABI (read functions) ───────────────────────────────────

REWARDS_DISTRIBUTOR_READ_ABI = [
    {
        "name": "claimable",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_tokenId", "type": "uint256"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
]

# ─── Reward Contract ABI (FeesVotingReward / BribeVotingReward) ────────────────

REWARD_READ_ABI = [
    {
        "name": "earned",
        "type": "function",
        "stateMutability": "view",
        "inputs": [
            {"name": "_token", "type": "address"},
            {"name": "_tokenId", "type": "uint256"},
        ],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "tokenRewardsPerEpoch",
        "type": "function",
        "stateMutability": "view",
        "inputs": [
            {"name": "_token", "type": "address"},
            {"name": "_epochStart", "type": "uint256"},
        ],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "rewardsListLength",
        "type": "function",
        "stateMutability": "view",
        "inputs": [],
        "outputs": [{"name": "", "type": "uint256"}],
    },
    {
        "name": "rewards",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_index", "type": "uint256"}],
        "outputs": [{"name": "", "type": "address"}],
    },
]

# ─── RewardsSugar ABI ──────────────────────────────────────────────────────────

_LP_EPOCH_REWARD_COMPONENTS = [
    {"name": "token", "type": "address"},
    {"name": "amount", "type": "uint256"},
]

_LP_EPOCH_COMPONENTS = [
    {"name": "ts", "type": "uint256"},
    {"name": "lp", "type": "address"},
    {"name": "votes", "type": "uint256"},
    {"name": "emissions", "type": "uint256"},
    {
        "name": "bribes",
        "type": "tuple[]",
        "components": _LP_EPOCH_REWARD_COMPONENTS,
    },
    {
        "name": "fees",
        "type": "tuple[]",
        "components": _LP_EPOCH_REWARD_COMPONENTS,
    },
]

REWARDS_SUGAR_ABI = [
    {
        "name": "epochsLatest",
        "type": "function",
        "stateMutability": "view",
        "inputs": [
            {"name": "_limit", "type": "uint256"},
            {"name": "_offset", "type": "uint256"},
        ],
        "outputs": [{"name": "", "type": "tuple[]", "components": _LP_EPOCH_COMPONENTS}],
    },
    {
        "name": "epochsByAddress",
        "type": "function",
        "stateMutability": "view",
        "inputs": [
            {"name": "_limit", "type": "uint256"},
            {"name": "_offset", "type": "uint256"},
            {"name": "_address", "type": "address"},
        ],
        "outputs": [{"name": "", "type": "tuple[]", "components": _LP_EPOCH_COMPONENTS}],
    },
]

# ─── VeSugar ABI ───────────────────────────────────────────────────────────────

_LP_VOTES_COMPONENTS = [
    {"name": "lp", "type": "address"},
    {"name": "weight", "type": "uint256"},
]

_VE_NFT_COMPONENTS = [
    {"name": "id", "type": "uint256"},
    {"name": "account", "type": "address"},
    {"name": "decimals", "type": "uint8"},
    {"name": "amount", "type": "uint128"},
    {"name": "voting_amount", "type": "uint256"},
    {"name": "governance_amount", "type": "uint256"},
    {"name": "rebase_amount", "type": "uint256"},
    {"name": "expires_at", "type": "uint256"},
    {"name": "voted_at", "type": "uint256"},
    {"name": "votes", "type": "tuple[]", "components": _LP_VOTES_COMPONENTS},
    {"name": "token", "type": "address"},
    {"name": "permanent", "type": "bool"},
    {"name": "delegate_id", "type": "uint256"},
    {"name": "managed_id", "type": "uint256"},
]

VE_SUGAR_ABI = [
    {
        "name": "byAccount",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_account", "type": "address"}],
        "outputs": [{"name": "", "type": "tuple[]", "components": _VE_NFT_COMPONENTS}],
    },
    {
        "name": "byId",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_id", "type": "uint256"}],
        "outputs": [{"name": "", "type": "tuple", "components": _VE_NFT_COMPONENTS}],
    },
]


# ─── LpSugar ABI ──────────────────────────────────────────────────────────────

_LP_STRUCT_COMPONENTS = [
    {"name": "lp", "type": "address"},
    {"name": "symbol", "type": "string"},
    {"name": "decimals", "type": "uint8"},
    {"name": "liquidity", "type": "uint256"},
    {"name": "type", "type": "int24"},  # CL: tick spacing, V2: 0=stable, -1=volatile
    {"name": "tick", "type": "int24"},
    {"name": "sqrt_ratio", "type": "uint160"},
    {"name": "token0", "type": "address"},
    {"name": "reserve0", "type": "uint256"},
    {"name": "staked0", "type": "uint256"},
    {"name": "token1", "type": "address"},
    {"name": "reserve1", "type": "uint256"},
    {"name": "staked1", "type": "uint256"},
    {"name": "gauge", "type": "address"},
    {"name": "gauge_liquidity", "type": "uint256"},
    {"name": "gauge_alive", "type": "bool"},
    {"name": "fee", "type": "address"},
    {"name": "bribe", "type": "address"},
    {"name": "factory", "type": "address"},
    {"name": "emissions", "type": "uint256"},
    {"name": "emissions_token", "type": "address"},
    {"name": "emissions_cap", "type": "uint256"},
    {"name": "pool_fee", "type": "uint256"},
    {"name": "unstaked_fee", "type": "uint256"},
    {"name": "token0_fees", "type": "uint256"},
    {"name": "token1_fees", "type": "uint256"},
    {"name": "locked", "type": "uint256"},
    {"name": "emerging", "type": "uint256"},
    {"name": "created_at", "type": "uint32"},
    {"name": "nfpm", "type": "address"},
    {"name": "alm", "type": "address"},
    {"name": "root", "type": "address"},
]

LP_SUGAR_ABI = [
    {
        "name": "all",
        "type": "function",
        "stateMutability": "view",
        "inputs": [
            {"name": "_limit", "type": "uint256"},
            {"name": "_offset", "type": "uint256"},
            {"name": "_filter", "type": "uint256"},
        ],
        "outputs": [
            {"name": "", "type": "tuple[]", "components": _LP_STRUCT_COMPONENTS}
        ],
    },
    {
        "name": "byAddress",
        "type": "function",
        "stateMutability": "view",
        "inputs": [{"name": "_address", "type": "address"}],
        "outputs": [
            {"name": "", "type": "tuple", "components": _LP_STRUCT_COMPONENTS}
        ],
    },
]


# ═══════════════════════════════════════════════════════════════════════════════
# WRITE ABIs (Phase 3)
# ═══════════════════════════════════════════════════════════════════════════════

# ─── VotingEscrow Write ABI ────────────────────────────────────────────────────

VOTING_ESCROW_WRITE_ABI = [
    {
        "name": "createLock",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "_value", "type": "uint256"},
            {"name": "_lockDuration", "type": "uint256"},
        ],
        "outputs": [{"name": "", "type": "uint256"}],  # tokenId
    },
    {
        "name": "lockPermanent",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [{"name": "_tokenId", "type": "uint256"}],
        "outputs": [],
    },
    {
        "name": "increaseAmount",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "_tokenId", "type": "uint256"},
            {"name": "_value", "type": "uint256"},
        ],
        "outputs": [],
    },
    {
        "name": "increaseUnlockTime",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "_tokenId", "type": "uint256"},
            {"name": "_lockDuration", "type": "uint256"},
        ],
        "outputs": [],
    },
]

# ─── Voter Write ABI ──────────────────────────────────────────────────────────

VOTER_WRITE_ABI = [
    {
        "name": "vote",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "_tokenId", "type": "uint256"},
            {"name": "_poolVote", "type": "address[]"},
            {"name": "_weights", "type": "uint256[]"},
        ],
        "outputs": [],
    },
    {
        "name": "reset",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [{"name": "_tokenId", "type": "uint256"}],
        "outputs": [],
    },
    {
        "name": "poke",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [{"name": "_tokenId", "type": "uint256"}],
        "outputs": [],
    },
    {
        "name": "claimFees",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "_fees", "type": "address[]"},
            {"name": "_tokens", "type": "address[][]"},
            {"name": "_tokenId", "type": "uint256"},
        ],
        "outputs": [],
    },
    {
        "name": "claimBribes",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {"name": "_bribes", "type": "address[]"},
            {"name": "_tokens", "type": "address[][]"},
            {"name": "_tokenId", "type": "uint256"},
        ],
        "outputs": [],
    },
]

# ─── RewardsDistributor Write ABI ─────────────────────────────────────────────

REWARDS_DISTRIBUTOR_WRITE_ABI = [
    {
        "name": "claim",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [{"name": "_tokenId", "type": "uint256"}],
        "outputs": [{"name": "", "type": "uint256"}],
    },
]
