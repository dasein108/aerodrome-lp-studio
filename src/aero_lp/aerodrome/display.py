"""
Professional display formatting for Aerodrome positions
───────────────────────────────────────────────────────

Clean, readable output with proper price formatting and visual indicators.
"""

from typing import Dict, List, Tuple
from .cl_math import should_invert_price_display, format_price
from ..market_data import canonical_symbol, fetch_spot_prices_usd


def print_position(position: Dict) -> None:
    """Print a single position with professional formatting."""
    status = "✅ IN RANGE" if position["in_range"] else "⛔ OUT OF RANGE"
    location = f"staked  {position['gauge'][:10]}…" if position["staked"] else "unstaked (wallet)"
    
    # Determine if price should be inverted for readability
    invert = should_invert_price_display(position.get("token0_addr", ""))
    sym0, sym1 = position["sym0"], position["sym1"]
    
    # Format prices with appropriate inversion
    current_fmt = format_price(position["current_price"], invert, sym1, sym0)
    lower_fmt = format_price(position["price_lower"], invert, sym1, sym0)
    upper_fmt = format_price(position["price_upper"], invert, sym1, sym0)
    
    # When inverted, swap lower/upper for correct visual range
    if invert:
        lower_fmt, upper_fmt = upper_fmt, lower_fmt
    
    print(f"""
╔══════════════════════════════════════════════════════════════╗
  #{position['token_id']}  {position['pair']}  fee={position['fee_pct']:.4f}%
╠══════════════════════════════════════════════════════════════╣
  {location}   {status}
  Pool:   {position['pool']}
  Tick:   {position['current_tick']}  price={current_fmt}
  Range:  [{position['tick_lower']} {lower_fmt}] → [{position['tick_upper']} {upper_fmt}]
  Assets:
    {sym0:>8}: {position['amount0']:.8f}  ({position['ratio0']:.1f}%)
    {sym1:>8}: {position['amount1']:.8f}  ({position['ratio1']:.1f}%)
  Fees:
    {sym0:>8}: {position['uncollected0']:.8f}
    {sym1:>8}: {position['uncollected1']:.8f}
  Pending AERO: {position['pending_aero']:.6f}
╚══════════════════════════════════════════════════════════════╝""")


def print_summary(positions: List[Dict]) -> None:
    """Print summary statistics for all positions."""
    if not positions:
        print("\nNo active positions found.")
        return
    
    total_positions = len(positions)
    in_range_count = sum(1 for p in positions if p["in_range"])
    staked_count = sum(1 for p in positions if p["staked"])
    
    # Calculate total values using live market data with fallback hierarchy.
    total_value_usd = 0.0
    total_fees_usd = 0.0
    total_aero_pending = 0.0

    symbols: set[str] = {"AERO"}
    for pos in positions:
        sym0 = canonical_symbol(pos.get("sym0"), pos.get("token0_addr"))
        sym1 = canonical_symbol(pos.get("sym1"), pos.get("token1_addr"))
        if sym0:
            symbols.add(sym0)
        if sym1:
            symbols.add(sym1)

    price_snapshot = fetch_spot_prices_usd(symbols)

    for pos in positions:
        sym0_price, sym1_price = _resolve_position_prices(pos, price_snapshot.prices_usd)
        if sym0_price and sym1_price:
            pos_value = (pos["amount0"] * sym0_price) + (pos["amount1"] * sym1_price)
            fees_value = (pos["uncollected0"] * sym0_price) + (pos["uncollected1"] * sym1_price)
            total_value_usd += pos_value
            total_fees_usd += fees_value

        total_aero_pending += pos["pending_aero"]

    aero_price = price_snapshot.prices_usd.get("AERO", 0.0)
    aero_value_usd = total_aero_pending * aero_price
    
    print(f"\n{'='*70}")
    print(f"🌪️  AERODROME SLIPSTREAM PORTFOLIO SUMMARY")
    print(f"{'='*70}")
    print(f"📊 Total Positions: {total_positions}")
    print(f"✅ In Range: {in_range_count} ({in_range_count/total_positions*100:.1f}%)")
    print(f"🥩 Staked: {staked_count} ({staked_count/total_positions*100:.1f}%)")
    
    if total_value_usd > 0:
        print(f"💰 Estimated Portfolio Value: ${total_value_usd:,.2f}")
        print(f"💸 Uncollected Fees: ${total_fees_usd:.2f}")
    
    if total_aero_pending > 0:
        print(f"🎁 Pending AERO Rewards: {total_aero_pending:.6f} (~${aero_value_usd:.2f})")

    price_sources = sorted(set(price_snapshot.sources.values()))
    if price_sources:
        print(f"🛰️ Price Sources: {', '.join(price_sources)}")
    
    print(f"{'='*70}")


def print_recommendations(positions: List[Dict]) -> None:
    """Print optimization recommendations."""
    if not positions:
        return
    
    print(f"\n💡 OPTIMIZATION RECOMMENDATIONS")
    print(f"{'-'*50}")
    
    unstaked = [p for p in positions if not p["staked"]]
    out_of_range = [p for p in positions if not p["in_range"]]
    
    if unstaked:
        print(f"⚠️  {len(unstaked)} unstaked positions found:")
        for pos in unstaked:
            print(f"   • #{pos['token_id']} {pos['pair']}: Stake to earn AERO rewards!")
    
    if out_of_range:
        print(f"📊 {len(out_of_range)} positions out of range:")
        for pos in out_of_range:
            if pos["current_tick"] < pos["tick_lower"]:
                direction = "below"
            else:
                direction = "above"
            print(f"   • #{pos['token_id']} {pos['pair']}: Price {direction} range - consider adjusting")
    
    # Check for positions with significant uncollected fees
    high_fees = [p for p in positions if (p.get("uncollected0", 0) + p.get("uncollected1", 0)) > 0.001]
    if high_fees:
        print(f"💰 {len(high_fees)} positions have uncollected fees:")
        for pos in high_fees:
            fees_total = pos.get("uncollected0", 0) + pos.get("uncollected1", 0)
            print(f"   • #{pos['token_id']} {pos['pair']}: Collect fees worth ~{fees_total:.6f} tokens")
    
    if not unstaked and not out_of_range and not high_fees:
        print("✅ Portfolio looks optimized!")
        print("   • All positions staked")
        print("   • All positions in range") 
        print("   • Minimal uncollected fees")


def display_all_positions(positions: List[Dict]) -> None:
    """Display all positions with summary and recommendations."""
    print_summary(positions)
    
    if positions:
        print(f"\n📋 POSITION DETAILS")
        print(f"{'-'*64}")
        for position in positions:
            print_position(position)
    
    print_recommendations(positions)


def _resolve_position_prices(position: Dict, prices_usd: Dict[str, float]) -> Tuple[float, float]:
    """Resolve token prices with symbol/address normalization and pair-price derivation."""
    sym0 = canonical_symbol(position.get("sym0"), position.get("token0_addr"))
    sym1 = canonical_symbol(position.get("sym1"), position.get("token1_addr"))

    sym0_price = prices_usd.get(sym0, 0.0)
    sym1_price = prices_usd.get(sym1, 0.0)

    pair_price = float(position.get("current_price", 0.0) or 0.0)
    if pair_price > 0:
        if sym0_price <= 0 and sym1_price > 0:
            sym0_price = pair_price * sym1_price
        elif sym1_price <= 0 and sym0_price > 0:
            sym1_price = sym0_price / pair_price

    return sym0_price, sym1_price
