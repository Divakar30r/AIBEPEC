# PolMaster

{
  "PolicyType": Type of the policy. Some types mean more related tables data
  "PolicyNumber": Unique ID for a policy
  "SystemDate": Registration or start date of the policy
  "EffectiveDate": Effectiveness of the policy atmost 10 days behind System date
  "ExpirationDate": Maturity or benefits expiry date, always EffectiveDate+Term
  "PolicyStatus": Indicates current state. RPU (Reduced Paid Up) which can have active ppl.
  "Language": Communication language.
  "SumInsured": Total insured sum of the policy across all stakeholders,
  "ThirdParty": Sourced through a vendor
  "JurisdictionState": Indian states std. 2 letter convention. ROI - rest of India
  "Term": Number of years, followed with suffix 'Y'
  "Frequency": Mode of premium payment
}

## PolStakes
_Link: PolMaster.PolicyNumber = PolStakes.PolNumber_
{
  
  "PolicyNumber": linking field with PolMaster
  "StakerName": Name of Primary Insurer, Spouse and children dep. on PolicyType
  "StakerAge": Refer field rules depends on StakerCode.Unique
  "StakerCodes": [
    {
      "Unique": Multiple stakeholders per policy but one stakeholder one unique role for INS,SPS. CH(multiple possible)
      "Additional": Additional roles like Owner(OWN), payor(PAY)
    }
  ],
  "StakerContact": {
    "Address": Any city name
    "mobile": contact number
    "mail": mail id
  },
  "StakerStatus": [Active, Removed] Atleast one active if policy not expired
}