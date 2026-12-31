package team.winefox.local.mixin;

import com.github.tartaricacid.touhoulittlemaid.entity.projectile.MaidFishingHook;
import com.github.tartaricacid.touhoulittlemaid.entity.passive.EntityMaid;
import net.minecraft.world.item.ItemStack;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;
import team.winefox.local.WorkGoods;
import java.util.List;

@Mixin(value=MaidFishingHook.class,remap=false)
abstract class WorkFishing {
    @Inject(method="spawnLoot",at=@At("HEAD"))
    private void pcar$cast(List<ItemStack> drops, EntityMaid m,CallbackInfo ci){WorkGoods.hooked(m,true);}
    @Inject(method="spawnLoot",at=@At("RETURN"))
    private void pcar$reeled(List<ItemStack> drops,EntityMaid m,CallbackInfo ci){WorkGoods.hooked(m,false);}
}
