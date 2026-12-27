"""Word lists for the name rules, all in lower case. English only, like the rest of the vault."""

from typing import Final


def _set(words: str) -> frozenset[str]:
    return frozenset(words.split())


TITLES: Final = _set(
    """bapak bu capt captain dame doctor don doña dr fr frau herr hon ibu judge justice lady lord
    madame miss mlle mme monsieur mr mrs ms mx nurse pak prof professor rev reverend señor
    señora señorita sgt signor signora sir sr sra srta"""
)

# Parts of a surname that say nothing alone.
PARTICLES: Final = _set(
    """abu al bat ben bin binti da das de del della den der des di do dos du e el ibn la las le les
    los mac mc ni ní o of san st ten ter the van vande vander vom von wa y zu zum zur"""
)

# Endings that make the words before them a company, whatever they are.
LEGAL_ENDINGS: Final = _set(
    """ab ag aps as asa bhd bv cic cio corp corporation gmbh inc incorporated kg kk lda limited llc
    llp lp ltd ltda nv oy oyj plc pte pty pvt sa sarl sas sdn sl spa srl"""
)
# Endings that companies share, so that the words before them are what people call it.
TRADE_ENDINGS: Final = _set(
    """advisors advisory agency analytics associates bank brewing brothers capital care clinic co
    company consultancy consultants consulting cooperative dental design electronics energy
    engineering enterprises events exports finance foods foundation freight group holdings
    hotels imports industries insurance international investments jewellers kitchen labs law
    lettings logistics management manufacturing media mills motors partners pharma
    pharmaceuticals pharmacy press private properties provisions publishing robotics
    seafoods securities services shelter shipping software solicitors solutions sons studio
    studios supplies surgery systems technologies technology textiles tools traders trading
    transport travel trust turbines ventures works"""
)

# Roles, defined terms and small words. A find made only of these is not a name.
GENERIC: Final = _set(
    """a account accounts admin administration administrator adviser agent agreement all an and
    annual any appendix applicant application approver are as assistant at attention auditor
    author bank be board borrower branch business buyer by can candidate care case chair
    chairman chairperson chairwoman chief claim claimant client clients commercial committee
    company complaint compliance confidential consignee consultant contact contract
    contractor contractors council counsel couple court customer customers dear defendant
    delivery department deputy desk director directors division doctor document driver
    employee employees employer engineer engineering everyone executive external facilities
    family finance financial for founder friend friends from guarantor guard he head hello
    help her hi him his hr human i if in individual information internal invoice is it its
    landlord lawyer lead leader legal lender letter line madam management manager managers
    market marketing master me member members memo memorandum minutes my no not nurse of off
    office officer officers on operations operator or order our owner parent parents parties
    partner partners party patient people person personnel plaintiff planner planning police
    policy president principal procurement product programme project property purchase
    purchaser purchasing quality quarterly recipient record reference region register
    registered report representative resources review risk sale sales schedule secretary
    section security seller senior service services shareholder shareholders she shipper
    signatory signature signed sir sirs site so staff statement store student supervisor
    supplier suppliers support table teacher team teams technical tenant tenants that the
    their them they this title to trainer treasurer trustee trustees us user users vendor
    visitor visitors warehouse was we who witness worker workers you your yours"""
)

# Names that are also everyday words. Found as a name, they are hidden except in lower case.
EVERYDAY: Final = _set(
    """amber angel april archer art august autumn baker ball banks bay bell berry best bill bird
    bishop black blue bond bright brook brown buck bush butler carpenter carter case cash
    chance chase church clark clay clear cliff close coast cole cook cooper corner court
    crystal daisy dale dawn day dean drew duke eagle earl east england eve faith farmer
    field fields first fisher forest fox frank gale garden gardener gene general giles glen
    global gold golden good grace grant gray green grey guy hall harbor harbour hardy heart
    heath high hill home hood hope hunt hunter ice iris iron ivory ivy jack jade jasmine jay
    jean jewel joy june just key king knight lake lamb lance land lane laurel lawn lily
    little long lord lotus love low major mark market marsh marshal mason may mercy mile
    miles mill miller min moon moor national new nice noble north nurse oak ocean old olive
    open pace page park parker patience pearl penny pike piper pitt plain pool pope porter
    potter power powers precious price pride prime prince quick rail rain ray red reed rich
    ridge ring river rivers rob robin rock rose round royal ruby rush sage sand savage sea
    second sharp shepherd shore short silver singer sky skye small smart smith snow song
    south spring star stern stone storm street strong sue summer summit sun swan swift
    tailor tan taylor teller temple thorn tower town trade tree true turner union united
    unity valley victor victory violet walker wall ward water waters way weaver wells west
    white wild will winter wise wolf wood woods world yellow york young"""
)
