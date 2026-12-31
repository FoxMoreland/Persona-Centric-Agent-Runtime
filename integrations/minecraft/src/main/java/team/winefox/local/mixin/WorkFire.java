package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.entity.item.EntityExtinguishingAgent;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import team.winefox.local.WorkGoods;

@Mixin(value=EntityExtinguishingAgent.class,remap=false)
abstract class WorkFire {
    @Inject(method="removeEntityFire",at=@At("HEAD"))
    private void pcar$before(CallbackInfo ci){WorkGoods.fire((EntityExtinguishingAgent)(Object)this,true);}
    @Inject(method="removeEntityFire",at=@At("RETURN"))
    private void pcar$after(CallbackInfo ci){WorkGoods.fire((EntityExtinguishingAgent)(Object)this,false);}
}
